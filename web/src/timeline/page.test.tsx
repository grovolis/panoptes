import { cleanup, fireEvent, screen, within } from "@testing-library/preact";
import { afterEach, expect, onTestFinished, test, vi } from "vitest";

import { deletedClassesIn, held, ruleFor } from "../test-helpers";
import {
  ALERT,
  BACKUP,
  DISK,
  event,
  EVENING,
  H,
  issue,
  listBody,
  MIN,
  NOW,
  openTimeline,
  SPELL,
  stubWidth,
  TODAY,
  UPDATE,
  WINDOW,
  windowBody,
  windowOf,
} from "./test-evening";

afterEach(() => {
  window.localStorage.clear();
  vi.unstubAllGlobals();
});

const list = () => screen.findByRole("region", { name: "What happened" });

async function rowOf(name: RegExp) {
  return within(await list()).findByRole("button", { name });
}

test("the list and the lanes are one screen, each from its own read", async () => {
  const fetched = openTimeline();
  const panel = await list();
  await within(panel).findByRole("button", { name: /Backup running/ });
  expect(document.title).toBe("Timeline · Panoptes");
  // It fills the window under the bar, with no page box around it.
  expect(document.querySelector("main > .tl")).not.toBeNull();
  expect(
    screen.getByRole("heading", { level: 1, name: "Every host on one clock" }),
  ).toBeVisible();
  expect(fetched.to(`GET ${TODAY}`)).toHaveLength(1);
  expect(fetched.to(`GET ${WINDOW}`)).toHaveLength(1);
  expect(screen.queryByRole("group", { name: "Show as" })).toBeNull();
  const range = screen.getByRole("group", { name: "Range" });
  expect(
    within(range)
      .getAllByRole("button")
      .map((b) => b.textContent),
  ).toEqual(["Today", "7 days", "30 days", "Everything kept"]);
  expect(
    screen.getByRole("link", { name: "Timeline", current: "page" }),
  ).toBeInTheDocument();
  expect(deletedClassesIn()).toEqual([]);
});

test("an address of either old view opens the same screen, and the kept choice is dropped", async () => {
  window.localStorage.setItem("panoptes.timeline", "lanes");
  openTimeline({}, "/timeline?view=lanes");
  expect(await list()).toBeInTheDocument();
  expect(await screen.findByRole("group", { name: "db-1" })).toBeVisible();
  expect(window.localStorage.getItem("panoptes.timeline")).toBeNull();
  cleanup();
  openTimeline({}, "/timeline?view=list");
  expect(await list()).toBeInTheDocument();
  expect(await screen.findByRole("group", { name: "db-1" })).toBeVisible();
});

test("what happened is listed by part of the day, with what is known now", async () => {
  openTimeline();
  const evening = await screen.findByRole("region", { name: "This evening" });
  expect(
    within(evening)
      .getAllByRole("button")
      .map((row) => row.textContent),
  ).toEqual([
    "22:40Alert sent: Disk nearly fullpostgres on db-1, delivered to Phone",
    "19:10New: Disk nearly fullpostgres on db-1, began togetherNeeds you",
    "19:10New: Backup running far longer than usualbackup on db-1, last seen 22:42, began together",
  ]);
  expect(within(evening).getByText("Needs you")).toHaveClass("chip", "amber");
  expect(
    screen.getByRole("region", { name: "This afternoon" }),
  ).toHaveTextContent(
    "Home Assistant Core updated 2026.11.0 → 2026.12.0123 issues came and went with it",
  );
  expect(
    screen.getByText("4 things happened since midnight. One still needs you."),
  ).toBeVisible();
});

test("a row says what became of an issue, and hides only that it is new", async () => {
  openTimeline({
    "GET /api/events": listBody([
      event({
        kind: "issue_resolved",
        issue: issue(5, "Backup slow", { resolved_by: "owner" }),
      }),
      event({ issue: issue(5, "Backup slow") }),
    ]),
  });
  expect(await screen.findByText("Resolved:")).not.toHaveClass("sr");
  expect(screen.getByText("New:")).toHaveClass("sr");
  expect(
    screen.getByText("postgres on db-1, resolved by you"),
  ).toBeInTheDocument();
});

test("choosing a row marks its bar and opens its sheet", async () => {
  openTimeline();
  const row = await rowOf(/Backup running/);
  expect(row).not.toHaveAttribute("aria-current");
  fireEvent.click(row);
  expect(row).toHaveAttribute("aria-current", "true");
  expect(
    screen.getByRole("button", {
      name: /^Backup running.*db-1/,
      pressed: true,
    }),
  ).toHaveClass("tl-mark");
  const sheet = screen.getByRole("region", {
    name: "Backup running far longer than usual",
  });
  expect(sheet).toHaveClass("tl-sheet", "glass");
  expect(
    within(sheet).getByRole("link", { name: "Read the logs from 19:05" }),
  ).toBeVisible();
  // One thing is chosen at a time.
  expect(document.querySelectorAll('[aria-current="true"]')).toHaveLength(1);
  expect(
    document.querySelectorAll('.tl-mark[aria-pressed="true"]'),
  ).toHaveLength(1);
});

test("a row for an ending marks the bar it ends", async () => {
  const back = event({
    kind: "host_back",
    at_ms: NOW - H,
    stream: null,
    host: { issue_id: null, since_ms: NOW - 2 * H },
  });
  openTimeline({
    "GET /api/events": listBody([back]),
    [`GET ${WINDOW}`]: windowOf([
      event({
        kind: "host_unreachable",
        at_ms: NOW - 2 * H,
        until_ms: NOW - H,
        stream: null,
      }),
    ]),
  });
  fireEvent.click(await rowOf(/db-1 answers again/));
  expect(
    await screen.findByRole("button", {
      name: /^db-1 stopped answering/,
      pressed: true,
    }),
  ).toBeInTheDocument();
  // The sheet has the row's own words, not the bar's.
  expect(
    screen.getByRole("region", { name: "db-1 answers again" }),
  ).toHaveClass("tl-sheet");
});

test("choosing a row older than the lanes' window moves the window to it", async () => {
  const at = NOW - 20 * 24 * H;
  const old = event({
    at_ms: at,
    issue: issue(6, "Bluetooth proxy transaction failures"),
    spell: { ...SPELL, end_ms: at + H, latest: false },
  });
  const fetched = openTimeline(
    {
      "GET /api/events": listBody([...EVENING, old]),
      [`GET ${WINDOW}`]: (call: { path: string }) => {
        const to = Number(new URLSearchParams(call.path).get("to_ms"));
        return windowOf(to < NOW ? [old] : EVENING)(call);
      },
    },
    "/timeline?range=30d",
  );
  // Beside a longer list the lanes show the week the hub gives at most.
  await rowOf(/Bluetooth proxy/);
  expect(fetched.to(`GET ${WINDOW}`)[0]?.path).toContain(
    `from_ms=${String(NOW - 168 * H)}`,
  );
  fireEvent.click(await rowOf(/Bluetooth proxy/));
  expect(window.location.search).toBe(`?range=30d&to=${String(at + 42 * H)}`);
  expect(
    await screen.findByRole("button", {
      name: /^Bluetooth proxy.*db-1/,
      pressed: true,
    }),
  ).toBeInTheDocument();
  // The sheet stays with what was chosen as the window moves on.
  fireEvent.click(screen.getByRole("button", { name: "Later" }));
  expect(
    screen.getByRole("region", {
      name: "Bluetooth proxy transaction failures",
    }),
  ).toBeInTheDocument();
});

test("a row the lanes do not draw opens its sheet and marks nothing", async () => {
  openTimeline({ [`GET ${WINDOW}`]: windowOf([UPDATE]) });
  fireEvent.click(await rowOf(/New: Disk nearly full/));
  const sheet = screen.getByRole("region", { name: "Disk nearly full" });
  expect(within(sheet).getByText("At today 19:10")).toBeVisible();
  expect(
    screen.queryByRole("button", { pressed: true, name: /db-1/ }),
  ).toBeNull();
});

test("choosing a mark brings its row into view and marks it", async () => {
  const seen: Element[] = [];
  Element.prototype.scrollIntoView = function (this: Element) {
    seen.push(this);
  };
  try {
    openTimeline();
    const row = await rowOf(/Backup running/);
    fireEvent.click(
      await screen.findByRole("button", {
        name: /^Backup running.*backup on db-1/,
      }),
    );
    expect(row).toHaveAttribute("aria-current", "true");
    await vi.waitFor(() => {
      expect(seen).toContain(row);
    });
  } finally {
    // jsdom has none of its own.
    Reflect.deleteProperty(Element.prototype, "scrollIntoView");
  }
});

test("the range sets the lanes' window, to the latest week beside the longer ones", async () => {
  const fetched = openTimeline({}, `/timeline?to=${String(NOW - 50 * H)}`);
  await rowOf(/Backup running/);
  const week = /^Thu 26 22:47 to today 22:47$/;
  for (const [name, address, window] of [
    ["7 days", "?range=7d", week],
    ["Today", "", /^Yesterday 22:47 to today 22:47$/],
    ["30 days", "?range=30d", week],
    ["Everything kept", "?range=all", week],
  ] as const) {
    fireEvent.click(screen.getByRole("button", { name }));
    expect(location.search).toBe(address);
    expect(await screen.findByText(window)).toBeVisible();
  }
  expect(fetched.to(`GET ${WINDOW}`)[1]?.path).toContain(
    `from_ms=${String(NOW - 168 * H)}&to_ms=${String(NOW)}`,
  );
});

test("choosing does not read the list again, however long it has been open", async () => {
  const range = `/api/events?since_ms=${String(NOW - 7 * 24 * H)}`;
  const fetched = openTimeline(
    {
      [`GET ${range}`]: listBody([ALERT, DISK], "1799.1"),
      [`GET ${range}&cursor=1799.1`]: listBody([UPDATE]),
    },
    "/timeline?range=7d",
  );
  await rowOf(/Alert sent/);
  fireEvent.click(
    within(await list()).getByRole("button", { name: "Earlier" }),
  );
  await rowOf(/Home Assistant Core updated/);
  vi.setSystemTime(NOW + 3 * MIN);
  fireEvent.click(await rowOf(/Alert sent/));
  fireEvent.click(await screen.findByRole("button", { name: /^db-1/ }));
  expect(await rowOf(/Home Assistant Core updated/)).toBeVisible();
  expect(fetched.to("GET /api/events")).toHaveLength(2);
});

test("a choice goes with the kind that removes it, and stays where it is still drawn", async () => {
  openTimeline({
    "GET /api/events": ({ path }) =>
      listBody(
        path.includes("kind=alerts")
          ? []
          : path.includes("kind=issues")
            ? [DISK, BACKUP]
            : EVENING,
      ),
    [`GET ${WINDOW}`]: (call) =>
      windowOf(
        call.path.includes("kind=alerts")
          ? []
          : call.path.includes("kind=issues")
            ? [DISK, BACKUP]
            : EVENING,
      )(call),
  });
  fireEvent.click(await rowOf(/Backup running/));
  const kinds = within(screen.getByRole("group", { name: "Kind of event" }));
  fireEvent.click(kinds.getByRole("button", { name: "Issues" }));
  await vi.waitFor(() => {
    expect(screen.queryByRole("button", { name: /Core updated/ })).toBeNull();
  });
  expect(await rowOf(/Backup running/)).toHaveAttribute("aria-current", "true");
  expect(document.querySelector(".tl-sheet")).not.toBeNull();
  fireEvent.click(kinds.getByRole("button", { name: "Alerts" }));
  await screen.findByText(/^Nothing of that kind happened/);
  await vi.waitFor(() => {
    expect(document.querySelector(".tl-sheet")).toBeNull();
  });
  // It is let go, and does not come back with the list it was in.
  fireEvent.click(kinds.getByRole("button", { name: "Everything" }));
  expect(await rowOf(/Backup running/)).not.toHaveAttribute("aria-current");
  expect(document.querySelector(".tl-sheet")).toBeNull();
});

test("a choice goes with the range that leaves it behind", async () => {
  const old = event({
    at_ms: NOW - 20 * 24 * H,
    issue: issue(6, "Bluetooth proxy"),
    spell: { ...SPELL, end_ms: NOW - 19 * 24 * H, latest: false },
  });
  openTimeline(
    {
      "GET /api/events": listBody([...EVENING, old]),
      [`GET ${TODAY}`]: listBody(EVENING),
      [`GET ${WINDOW}`]: (call: { path: string }) => {
        const to = Number(new URLSearchParams(call.path).get("to_ms"));
        return windowOf(to < NOW ? [old] : EVENING)(call);
      },
    },
    "/timeline?range=30d",
  );
  fireEvent.click(await rowOf(/Bluetooth proxy/));
  await screen.findByRole("button", { name: /^Bluetooth/, pressed: true });
  fireEvent.click(screen.getByRole("button", { name: "Today" }));
  await vi.waitFor(() => {
    expect(document.querySelector(".tl-sheet")).toBeNull();
  });
});

test("only a new choice is scrolled to, never a host opened or closed", async () => {
  const seen: Element[] = [];
  Element.prototype.scrollIntoView = function (this: Element) {
    seen.push(this);
  };
  try {
    openTimeline();
    fireEvent.click(await rowOf(/Backup running/));
    await vi.waitFor(() => {
      expect(seen.some((e) => e.matches(".tl-mark"))).toBe(true);
    });
    expect(seen.some((e) => e.matches(".tl-event"))).toBe(true);
    seen.length = 0;
    const host = screen.getByRole("button", { name: /^db-1/ });
    for (const expanded of ["true", "false"]) {
      fireEvent.click(host);
      await vi.waitFor(() => {
        expect(host).toHaveAttribute("aria-expanded", expanded);
      });
      await new Promise((done) => setTimeout(done, 20));
    }
    expect(seen).toEqual([]);
  } finally {
    // jsdom has none of its own.
    Reflect.deleteProperty(Element.prototype, "scrollIntoView");
  }
});

test("a mark the window moves to is scrolled to once it is drawn", async () => {
  const seen: Element[] = [];
  Element.prototype.scrollIntoView = function (this: Element) {
    seen.push(this);
  };
  try {
    // The issue came twice: the window drawn first holds its other time.
    const at = NOW - 20 * 24 * H;
    const before = event({
      at_ms: at,
      issue: issue(5, "Backup slow"),
      spell: { ...SPELL, end_ms: at + H, latest: false },
    });
    const since = event({
      kind: "issue_returned",
      issue: issue(5, "Backup slow"),
      spell: SPELL,
    });
    openTimeline(
      {
        "GET /api/events": listBody([since, before]),
        [`GET ${WINDOW}`]: (call: { path: string }) => {
          const to = Number(new URLSearchParams(call.path).get("to_ms"));
          return windowOf(to < NOW ? [before] : [since])(call);
        },
      },
      "/timeline?range=30d",
    );
    const drawn = await screen.findByRole("button", {
      name: /^Backup slow, .*19:10/,
    });
    fireEvent.click(await rowOf(/New: Backup slow/));
    const mark = await screen.findByRole("button", {
      name: /^Backup slow, .*22:47/,
      pressed: true,
    });
    await vi.waitFor(() => {
      expect(seen).toContain(mark);
    });
    expect(seen.filter((e) => e.matches(".tl-mark"))).toEqual([mark]);
    expect(drawn).not.toBe(mark);
  } finally {
    // jsdom has none of its own.
    Reflect.deleteProperty(Element.prototype, "scrollIntoView");
  }
});

test("closing gives the focus back to the row that was chosen", async () => {
  openTimeline();
  const row = await rowOf(/Backup running/);
  fireEvent.click(row);
  const close = screen.getByRole("button", { name: "Close" });
  close.focus();
  fireEvent.click(close);
  expect(row).toHaveFocus();
});

test("closing with the list folded gives the focus to the button that shows it", async () => {
  // The lanes draw none of it, so there is no mark to go back to either.
  openTimeline({ [`GET ${WINDOW}`]: windowOf([UPDATE]) });
  fireEvent.click(await rowOf(/Backup running/));
  fireEvent.click(screen.getByRole("button", { name: "Fold the list" }));
  const close = screen.getByRole("button", { name: "Close" });
  close.focus();
  fireEvent.click(close);
  expect(screen.getByRole("button", { name: "Show the list" })).toHaveFocus();
});

test("the kind and the host narrow both reads, and stay in the address", async () => {
  const fetched = openTimeline({
    "GET /api/events": ({ path }) =>
      listBody(path.includes("kind") ? [] : EVENING),
  });
  await rowOf(/Backup running/);
  const kinds = screen.getByRole("group", { name: "Kind of event" });
  fireEvent.click(within(kinds).getByRole("button", { name: "Alerts" }));
  await screen.findByRole("option", { name: "db-1" });
  fireEvent.change(screen.getByLabelText("Host"), { target: { value: "1" } });
  expect(window.location.search).toBe("?kind=alerts&host=1");
  await screen.findByText("Nothing of that kind happened there in this time.");
  for (const read of ["GET /api/events", `GET ${WINDOW}`]) {
    const last = fetched.to(read).at(-1)?.path ?? "";
    expect(last).toContain("kind=alerts");
    expect(last).toContain("source_id=1");
  }
  // A host no longer watched is not offered.
  expect(
    within(screen.getByLabelText("Host"))
      .getAllByRole("option")
      .map((o) => o.textContent),
  ).toEqual(["All hosts", "db-1", "Home Assistant"]);
});

test("earlier rows are read on the owner's ask, from where the page ended", async () => {
  const fetched = openTimeline({
    [`GET ${TODAY}`]: listBody([ALERT], "1799.1"),
    [`GET ${TODAY}&cursor=1799.1`]: listBody([UPDATE]),
  });
  await rowOf(/Disk nearly full/);
  const earlier = within(await list()).getByRole("button", { name: "Earlier" });
  fireEvent.click(earlier);
  await rowOf(/Home Assistant Core updated/);
  expect(await rowOf(/Disk nearly full/)).toBeVisible();
  expect(fetched.to(`GET ${TODAY}&cursor=1799.1`)).toHaveLength(1);
  expect(
    within(await list()).queryByRole("button", { name: "Earlier" }),
  ).toBeNull();
  // The list's own Earlier leaves the lanes where they were.
  expect(window.location.search).toBe("");
  expect(fetched.to(`GET ${WINDOW}`)).toHaveLength(1);
});

test("a list or lanes that cannot be read say so, and are read again on the owner's ask", async () => {
  const refused = { status: 500, body: { detail: "The hub is busy." } };
  openTimeline({
    "GET /api/events": [refused, listBody(EVENING)],
    [`GET ${WINDOW}`]: [refused, windowBody(EVENING)],
  });
  const panel = await list();
  await within(panel).findByText("The hub is busy.");
  // Each half stands without the other.
  fireEvent.click(within(panel).getByRole("button", { name: "Try again" }));
  await rowOf(/Backup running/);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("group", { name: "files-1" })).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a range with nothing in it says so and draws no sheet", async () => {
  openTimeline({
    "GET /api/events": listBody([]),
    [`GET ${WINDOW}`]: windowOf([]),
  });
  await screen.findByText("Nothing happened in this time.");
  await screen.findByText("Nothing happened on any host in this window.");
  expect(document.querySelector(".tl-sheet")).toBeNull();
  // Nothing is drawn, so nothing needs a key.
  expect(screen.queryByRole("region", { name: "Key" })).toBeNull();
});

test("with nothing in the list, what still needs the owner opens only on their ask", async () => {
  openTimeline({ "GET /api/events": listBody([]) });
  const [bar] = await screen.findAllByRole("button", {
    name: /^Disk nearly full/,
  });
  expect(document.querySelector(".tl-sheet")).toBeNull();
  fireEvent.click(bar as HTMLElement);
  expect(screen.getByRole("region", { name: "Disk nearly full" })).toHaveClass(
    "tl-sheet",
  );
});

test("text from a log is shown as text, in the list, on the lanes and in the sheet", async () => {
  const nasty = event({
    issue: issue(4, "<img src=x onerror=alert(1)>", { bucket: "needs" }),
    spell: SPELL,
  });
  openTimeline({
    "GET /api/events": listBody([nasty]),
    [`GET ${WINDOW}`]: windowOf([nasty]),
  });
  await screen.findByRole("heading", {
    level: 2,
    name: "<img src=x onerror=alert(1)>",
  });
  expect(document.querySelector("img[src='x']")).toBeNull();
});

test("a service is shown within its host, with the way back to the whole host", async () => {
  openTimeline(
    { "GET /api/events": listBody([DISK]) },
    "/timeline?range=30d&host=1&service=7",
  );
  await screen.findByText(/Only postgres\./);
  expect(
    screen.getByRole("link", { name: "Show the whole host" }),
  ).toHaveAttribute("href", "/timeline?range=30d&host=1");
});

test("the list folds away to give the lanes the width, and the focus follows", async () => {
  openTimeline();
  await rowOf(/Backup running/);
  const page = document.querySelector(".tl");
  expect(page).toHaveClass("with-list");
  fireEvent.click(screen.getByRole("button", { name: "Fold the list" }));
  expect(screen.queryByRole("region", { name: "What happened" })).toBeNull();
  expect(page).not.toHaveClass("with-list");
  const show = screen.getByRole("button", { name: "Show the list" });
  expect(show).toHaveFocus();
  // The page keeps its heading.
  expect(
    screen.getByRole("heading", { level: 1, name: "Every host on one clock" }),
  ).toBeInTheDocument();
  fireEvent.click(show);
  expect(await list()).toHaveFocus();
});

test("in a narrow window the list lies over the lanes, and folds as a row is chosen", async () => {
  stubWidth(1100);
  openTimeline();
  await screen.findByRole("group", { name: "db-1" });
  expect(screen.queryByRole("region", { name: "What happened" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show the list" }));
  // The lanes keep their width under it.
  expect(document.querySelector(".tl")).not.toHaveClass("with-list");
  fireEvent.click(await rowOf(/Backup running/));
  expect(screen.queryByRole("region", { name: "What happened" })).toBeNull();
  expect(
    screen.getByRole("region", {
      name: "Backup running far longer than usual",
    }),
  ).toHaveFocus();
  // Escape folds the list before it closes the sheet under it.
  fireEvent.click(screen.getByRole("button", { name: "Show the list" }));
  fireEvent.keyDown(document.body, { key: "Escape" });
  expect(screen.queryByRole("region", { name: "What happened" })).toBeNull();
  expect(document.querySelector(".tl-sheet")).not.toBeNull();
  fireEvent.keyDown(document.body, { key: "Escape" });
  expect(document.querySelector(".tl-sheet")).toBeNull();
});

test("the lanes can be scrolled clear of what floats over them", () => {
  expect(ruleFor(".tl-canvas")).toMatch(/overflow-y:\s*auto/);
  const room = /calc\(min\(340px, 50vh\) \+ 32px\)/;
  expect(ruleFor(".tl-mark")).toMatch(
    new RegExp(`scroll-margin-bottom:\\s*${room.source}`),
  );
  expect(ruleFor(".tl-lanes")).toMatch(
    new RegExp(`padding-bottom:\\s*${room.source}`),
  );
  // The room is the sheet's own height at its most.
  expect(ruleFor(".tl-sheet")).toMatch(/max-height:\s*min\(340px, 50vh\)/);
  // And the key's, over the lanes' right end.
  expect(ruleFor(".tl-key.glass")).toMatch(/max-height:\s*min\(340px, 50vh\)/);
  expect(ruleFor(".tl")).toMatch(/overflow:\s*hidden/);
  // Nor is a card stretched, its buttons with it, out of the sheet's view.
  expect(ruleFor(".tl-sheet-body")).toMatch(/align-items:\s*flex-start/);
});

test("a host's long name is cut in its pill on the lanes", () => {
  expect(ruleFor(".tl-host")).toMatch(/max-width:/);
  expect(ruleFor(".tl-host")).toMatch(/text-overflow:\s*ellipsis/);
});

test("the column of times is a slot of one width", () => {
  expect(ruleFor(".tl-time")).toMatch(/flex:\s*0 0 38px/);
});

// Every element the page asks to have scrolled into view.
function scrolled(): Element[] {
  const seen: Element[] = [];
  Element.prototype.scrollIntoView = function (this: Element) {
    seen.push(this);
  };
  onTestFinished(() => {
    // jsdom has none of its own.
    Reflect.deleteProperty(Element.prototype, "scrollIntoView");
  });
  return seen;
}

const kind = (name: string) =>
  within(screen.getByRole("group", { name: "Kind of event" })).getByRole(
    "button",
    { name },
  );
const sheetNow = () => document.querySelector<HTMLElement>(".tl-sheet");

test("an issue that came twice is chosen as the time it came, not as the other", async () => {
  const at = NOW - 20 * 24 * H;
  const before = event({
    at_ms: at,
    until_ms: at + 2 * H,
    issue: issue(6, "Bluetooth proxy"),
    spell: { ...SPELL, end_ms: at + H, latest: false },
  });
  const since = event({
    kind: "issue_returned",
    at_ms: NOW - 2 * H,
    issue: issue(6, "Bluetooth proxy"),
    spell: SPELL,
  });
  openTimeline(
    {
      "GET /api/events": listBody([since, before]),
      [`GET ${TODAY}`]: listBody([since]),
      [`GET ${WINDOW}`]: (call: { path: string }) => {
        const to = Number(new URLSearchParams(call.path).get("to_ms"));
        return windowOf(to < NOW ? [before] : [since])(call);
      },
    },
    "/timeline?range=30d",
  );
  fireEvent.click(await rowOf(/New: Bluetooth proxy/));
  await screen.findByRole("button", {
    name: /^Bluetooth.*22:47/,
    pressed: true,
  });
  expect(
    within(sheetNow() as HTMLElement).getByRole("link", {
      name: "Read the logs from 22:42",
    }),
  ).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Today" }));
  // Only the time it came back is left, which nobody chose.
  await screen.findByRole("button", { name: /^Bluetooth.*20:47/ });
  await vi.waitFor(() => {
    expect(sheetNow()).toBeNull();
  });
  const row = await rowOf(/Came back: Bluetooth proxy/);
  expect(row).not.toHaveAttribute("aria-current");
  expect(document.querySelector('.tl-mark[aria-pressed="true"]')).toBeNull();
  fireEvent.click(row);
  expect(row).toHaveAttribute("aria-current", "true");
  expect(
    within(sheetNow() as HTMLElement).getByRole("link", {
      name: "Read the logs from 20:42",
    }),
  ).toBeVisible();
});

test("what is chosen is told as the reads now have it", async () => {
  const facts = {
    story_id: 1,
    resolved_ms: NOW,
    summary: "It has room again.",
  };
  const settled = event({
    until_ms: NOW,
    issue: issue(4, "Disk nearly full", facts),
    spell: SPELL,
  });
  const answers = ({ path }: { path: string }) =>
    path.includes("kind=issues") ? [settled] : EVENING;
  openTimeline({
    "GET /api/events": (call) => listBody(answers(call)),
    [`GET ${WINDOW}`]: (call) => windowOf(answers(call))(call),
  });
  fireEvent.click(await rowOf(/New: Disk nearly full/));
  expect(sheetNow()).toHaveTextContent("Needs you");
  fireEvent.click(kind("Issues"));
  await vi.waitFor(() => {
    expect(sheetNow()).toHaveTextContent("It has room again.");
  });
  expect(sheetNow()).toHaveTextContent("Resolved after 3 h");
  expect(sheetNow()).not.toHaveTextContent("Needs you");
  expect(sheetNow()).not.toHaveTextContent("94 %");
  // What was last known of it stays as the window moves off it.
  fireEvent.click(screen.getByRole("button", { name: "Earlier" }));
  await screen.findByText(/to today 10:47$/);
  expect(sheetNow()).toHaveTextContent("It has room again.");
});

test("what is chosen never goes back to older facts as its bar leaves the window", async () => {
  const settled = event({
    until_ms: NOW,
    issue: issue(4, "Disk nearly full", {
      resolved_ms: NOW,
      summary: "It has room again.",
    }),
    spell: SPELL,
  });
  let read = 0;
  openTimeline({
    [`GET ${WINDOW}`]: (call: { path: string }) => {
      const to = Number(new URLSearchParams(call.path).get("to_ms"));
      if (to >= NOW) return windowOf(EVENING)(call);
      read += 1;
      const { body } = windowOf(read === 1 ? [settled] : [])(call);
      return { body: { ...body, now_ms: NOW + read * MIN } };
    },
  });
  fireEvent.click(await rowOf(/New: Disk nearly full/));
  expect(sheetNow()).toHaveTextContent("Needs you");
  fireEvent.click(screen.getByRole("button", { name: "Earlier" }));
  await vi.waitFor(() => {
    expect(sheetNow()).toHaveTextContent("It has room again.");
  });
  // Only the list, read before, still holds it.
  fireEvent.click(screen.getByRole("button", { name: "Earlier" }));
  await vi.waitFor(() => {
    expect(read).toBe(2);
    expect(document.querySelector('.tl-mark[aria-pressed="true"]')).toBeNull();
  });
  expect(sheetNow()).toHaveTextContent("It has room again.");
  expect(sheetNow()).not.toHaveTextContent("Needs you");
});

test("the list's own Earlier never brings back older facts of what is chosen", async () => {
  const settled = event({
    until_ms: NOW,
    issue: issue(4, "Disk nearly full", {
      resolved_ms: NOW,
      summary: "It has room again.",
    }),
    spell: SPELL,
  });
  let read = 0;
  openTimeline({
    [`GET ${TODAY}`]: listBody(EVENING, "1799.1"),
    [`GET ${TODAY}&cursor=1799.1`]: () => {
      const { body } = listBody([UPDATE]);
      return { body: { ...body, now_ms: NOW + 3 * MIN } };
    },
    [`GET ${WINDOW}`]: (call: { path: string }) => {
      const to = Number(new URLSearchParams(call.path).get("to_ms"));
      if (to >= NOW) return windowOf(EVENING)(call);
      read += 1;
      const { body } = windowOf(read === 1 ? [settled] : [])(call);
      return { body: { ...body, now_ms: NOW + read * MIN } };
    },
  });
  fireEvent.click(await rowOf(/New: Disk nearly full/));
  const panel = await list();
  const lanesEarlier = () =>
    screen
      .getAllByRole("button", { name: "Earlier" })
      .find((button) => !panel.contains(button)) as HTMLElement;
  fireEvent.click(lanesEarlier());
  await vi.waitFor(() => {
    expect(sheetNow()).toHaveTextContent("It has room again.");
  });
  fireEvent.click(lanesEarlier());
  await vi.waitFor(() => {
    expect(read).toBe(2);
    expect(document.querySelector('.tl-mark[aria-pressed="true"]')).toBeNull();
  });
  // The page added is read later than the rows above it, which are no newer.
  fireEvent.click(within(panel).getByRole("button", { name: "Earlier" }));
  await rowOf(/Home Assistant Core updated 2026/);
  await vi.waitFor(() => {
    expect(within(panel).queryByRole("button", { name: "Earlier" })).toBeNull();
  });
  expect(sheetNow()).toHaveTextContent("It has room again.");
  expect(sheetNow()).not.toHaveTextContent("Needs you");
});

test("an ending stays the ending that was chosen as its issue's facts change", async () => {
  const at = NOW - 23 * H;
  const words = (summary: string) => issue(5, "Backup slow", { summary });
  const bar = event({
    at_ms: at - H,
    until_ms: at,
    issue: words("Known since."),
    spell: { ...SPELL, end_ms: at - MIN },
  });
  const ended = event({
    kind: "issue_resolved",
    at_ms: at,
    issue: { ...words("Known then."), resolved_by: "owner" },
  });
  openTimeline(
    {
      "GET /api/events": listBody([ended]),
      [`GET ${TODAY}`]: listBody([ALERT]),
      [`GET ${WINDOW}`]: windowOf([bar]),
    },
    "/timeline?range=7d",
  );
  fireEvent.click(await rowOf(/Resolved: Backup slow/));
  fireEvent.click(screen.getByRole("button", { name: "Today" }));
  await rowOf(/Alert sent/);
  await vi.waitFor(() => {
    expect(sheetNow()).toHaveTextContent("Known since.");
  });
  expect(sheetNow()).toHaveTextContent("Resolved by you");
  expect(
    within(sheetNow() as HTMLElement).getByRole("link", {
      name: "Read the logs from 23:42",
    }),
  ).toBeVisible();
});

test("lanes that cannot be read for a new filter draw nothing of the old one, and can be asked for again", async () => {
  const refused = { status: 500, body: { detail: "The hub is busy." } };
  let refuse = true;
  const fetched = openTimeline({
    "GET /api/events": ({ path }) =>
      listBody(path.includes("kind=alerts") ? [] : EVENING),
    [`GET ${WINDOW}`]: (call) =>
      !call.path.includes("kind=alerts")
        ? windowOf(EVENING)(call)
        : refuse
          ? refused
          : windowOf([ALERT])(call),
  });
  fireEvent.click(await rowOf(/Backup running/));
  await screen.findByRole("button", { name: /^Backup.*db-1/, pressed: true });
  fireEvent.click(kind("Alerts"));
  await screen.findByText("The hub is busy.");
  await screen.findByText(/^Nothing of that kind happened/);
  expect(document.querySelector(".tl-mark")).toBeNull();
  expect(sheetNow()).toBeNull();
  refuse = false;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(
    await screen.findByRole("button", { name: /^Disk nearly full.*22:40/ }),
  ).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(fetched.to(`GET ${WINDOW}`).at(-1)?.path).toContain("kind=alerts");
  expect(sheetNow()).toBeNull();
});

test("a window moved to that cannot be read leaves the one before it, and can be asked for again", async () => {
  let refuse = true;
  openTimeline({
    [`GET ${WINDOW}`]: (call: { path: string }) => {
      const to = Number(new URLSearchParams(call.path).get("to_ms"));
      return to < NOW && refuse
        ? { status: 500, body: { detail: "The hub is busy." } }
        : windowOf(EVENING)(call);
    },
  });
  await screen.findByRole("button", { name: /^Backup running.*db-1/ });
  fireEvent.click(screen.getByRole("button", { name: "Earlier" }));
  await screen.findByText("The hub is busy.");
  expect(document.querySelector(".tl-mark")).not.toBeNull();
  refuse = false;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await screen.findByText(/to today 10:47$/);
  expect(screen.queryByText("The hub is busy.")).toBeNull();
});

test("closing gives the focus back to the very mark that was chosen", async () => {
  openTimeline();
  fireEvent.click(await screen.findByRole("button", { name: /^db-1/ }));
  const lane = within(
    await screen.findByRole("group", { name: "backup on db-1" }),
  );
  const bar = lane.getByRole("button");
  fireEvent.click(bar);
  // Its host's lane draws it too.
  expect(
    document.querySelectorAll('.tl-mark[aria-pressed="true"]'),
  ).toHaveLength(2);
  const close = () => {
    const button = screen.getByRole("button", { name: "Close" });
    button.focus();
    fireEvent.click(button);
  };
  close();
  expect(bar).toHaveFocus();
  // Gone with its host's services, it leaves the host's own.
  fireEvent.click(bar);
  fireEvent.click(screen.getByRole("button", { name: /^db-1/ }));
  close();
  expect(
    within(screen.getByRole("group", { name: "db-1" })).getByRole("button", {
      name: /^Backup running/,
    }),
  ).toHaveFocus();
});

test("a row that comes after its mark was chosen is scrolled to once, and no fold does it again", async () => {
  const seen = scrolled();
  const late = held(listBody(EVENING));
  openTimeline({ "GET /api/events": late.reply });
  fireEvent.click(
    await screen.findByRole("button", {
      name: /^Backup running.*backup on db-1/,
    }),
  );
  await vi.waitFor(() => {
    expect(seen.some((e) => e.matches(".tl-mark"))).toBe(true);
  });
  expect(seen.some((e) => e.matches(".tl-event"))).toBe(false);
  late.release();
  const row = await rowOf(/Backup running/);
  await vi.waitFor(() => {
    expect(seen).toContain(row);
  });
  seen.length = 0;
  fireEvent.click(screen.getByRole("button", { name: "Fold the list" }));
  fireEvent.click(screen.getByRole("button", { name: "Show the list" }));
  fireEvent.click(screen.getByRole("button", { name: /^db-1/ }));
  await rowOf(/Backup running/);
  await new Promise((done) => setTimeout(done, 20));
  expect(seen).toEqual([]);
});
