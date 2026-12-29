import { fireEvent, screen, within } from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import style from "../style.css?raw";
import { deletedClassesIn, ruleFor } from "../test-helpers";
import {
  BACKUP,
  DISK,
  event,
  EVENING,
  H,
  issue,
  listBody,
  NOW,
  openTimeline,
  SPELL,
  stubWidth,
  UPDATE,
  WINDOW,
  windowBody,
  windowOf,
} from "./test-evening";

afterEach(() => {
  window.localStorage.clear();
  vi.unstubAllGlobals();
});

const sheetOf = (name: string) => screen.findByRole("region", { name });

const css = style.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ");

// A declaration of a rule as a phone takes it, in px.
function phonePx(selector: string, property: string): number {
  const phone = css
    .split("@media (max-width: 820px) {")
    .slice(1)
    .map((rest) => rest.slice(0, rest.indexOf("} }") + 1))
    .join(" ");
  const body = phone.split(`${selector} {`)[1]?.split("}")[0] ?? "";
  const value = new RegExp(`(?:^|[; ])${property}: (\\d+)px`).exec(body)?.[1];
  return Number(value);
}

// Nearer the screen's edge than what floats below them, a sliver of each label
// shows beside the sheet.
test("on a phone the hours begin no nearer the edge than the sheet does", () => {
  expect(phonePx(".tl-hours > .tl-hour", "left")).toBeGreaterThanOrEqual(
    phonePx(".tl > .tl-sheet", "left"),
  );
});

test("every host on one clock, quiet ones too, grouped by network", async () => {
  openTimeline();
  expect(await screen.findByText("Warehouse")).toBeVisible();
  expect(screen.getByText("Yesterday 22:47 to today 22:47")).toBeVisible();
  for (const name of ["db-1", "Home Assistant", "files-1"]) {
    expect(screen.getByRole("group", { name })).toBeInTheDocument();
  }
  expect(
    within(screen.getByRole("group", { name: "db-1" })).getAllByRole("button"),
  ).toHaveLength(3);
  expect(screen.getByText("123 issues")).toBeInTheDocument();
  expect(deletedClassesIn()).toEqual([]);
});

test("the key names the marks that are drawn", async () => {
  openTimeline();
  const key = await sheetOf("Key");
  expect(key).toHaveClass("tl-key", "glass");
  expect(
    within(key)
      .getAllByRole("listitem")
      .map((item) => item.textContent),
  ).toEqual(["Needs you", "Still going", "Maintenance", "Alert"]);
});

test("what began before the window runs on to the canvas's edge, under the list", async () => {
  const old = event({
    at_ms: NOW - 72 * H,
    issue: issue(5, "Backup slow", { bucket: "wait" }),
    spell: SPELL,
  });
  openTimeline({ [`GET ${WINDOW}`]: windowOf([old]) });
  const bar = await screen.findByRole("button", { name: /^Backup slow/ });
  expect(bar.getAttribute("style")).toContain("max(-412px, -200%)");
  fireEvent.click(screen.getByRole("button", { name: "Fold the list" }));
  expect(
    screen.getByRole("button", { name: /^Backup slow/ }).getAttribute("style"),
  ).toContain("max(-36px, -200%)");
  // The figures are the stylesheet's own.
  expect(ruleFor(".tl-in")).toMatch(/inset:\s*0 64px 0 16px/);
  expect(ruleFor(".tl.with-list .tl-in")).toMatch(/left:\s*392px/);
});

test("the page opens on what needs you, and says what was going on around it", async () => {
  openTimeline();
  const sheet = await sheetOf("Disk nearly full");
  expect(
    within(sheet).getByRole("heading", { level: 2, name: "Disk nearly full" }),
  ).toBeVisible();
  expect(within(sheet).getByText("Needs you")).toBeVisible();
  expect(sheet.querySelector(".emblem")).toHaveClass("amber");
  expect(within(sheet).getByText("postgres on db-1")).toBeVisible();
  expect(within(sheet).getByText("The data volume is at 94 %.")).toBeVisible();
  expect(
    within(sheet).getByRole("link", { name: "Open the issue" }),
  ).toHaveAttribute("href", "/issues/4");
  expect(within(sheet).getByText("Since today 19:10")).toBeVisible();
  expect(within(sheet).getByText("3 h so far")).toBeVisible();
  expect(
    within(sheet).getByRole("heading", {
      level: 3,
      name: "Going on around 19:10",
    }),
  ).toBeVisible();
  expect(
    within(sheet).getByText(/^Nothing changed on db-1 between/),
  ).toBeVisible();
  const around = within(sheet).getByRole("button", {
    name: /^Same minute.*Backup running far longer than usual/,
  });
  around.focus();
  fireEvent.click(around);
  // What was pressed went with its sheet, so the next one has the focus.
  expect(
    screen.getByRole("region", {
      name: "Backup running far longer than usual",
    }),
  ).toHaveFocus();
});

test("a host out of reach is told in red, never in amber", async () => {
  const lost = event({
    kind: "host_unreachable",
    at_ms: NOW - 2 * H,
    stream: null,
  });
  openTimeline({
    "GET /api/events": listBody([lost]),
    [`GET ${WINDOW}`]: windowOf([lost]),
  });
  fireEvent.click(
    await screen.findByRole("button", { name: /^db-1 stopped answering/ }),
  );
  const sheet = await sheetOf("db-1 stopped answering");
  expect(sheet.querySelector(".emblem")).toHaveClass("red");
  expect(within(sheet).getByText("Out of reach").closest(".chip")).toHaveClass(
    "red",
  );
});

test("the sheet folds to its head, and closes with the focus back at the mark", async () => {
  openTimeline();
  const sheet = await sheetOf("Disk nearly full");
  const fold = within(sheet).getByRole("button", { name: "Fold the details" });
  expect(fold).toHaveAttribute("aria-expanded", "true");
  fireEvent.click(fold);
  expect(within(sheet).queryByText("The data volume is at 94 %.")).toBeNull();
  const show = within(sheet).getByRole("button", { name: "Show the details" });
  expect(show).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(show);
  expect(within(sheet).getByText("The data volume is at 94 %.")).toBeVisible();
  const close = within(sheet).getByRole("button", { name: "Close" });
  close.focus();
  fireEvent.click(close);
  expect(document.querySelector(".tl-sheet")).toBeNull();
  expect(document.activeElement?.getAttribute("aria-label")).toBe(
    "Disk nearly full, postgres on db-1, 19:10",
  );
  expect(document.activeElement).toHaveAttribute("aria-pressed", "false");
});

test("a host opens to its services", async () => {
  openTimeline();
  const host = await screen.findByRole("button", { name: /^db-1/ });
  expect(host).toHaveAttribute("aria-expanded", "false");
  // What its amber bar says, in words.
  expect(host).toHaveTextContent("db-1, needs you");
  fireEvent.click(host);
  expect(host).toHaveAttribute("aria-expanded", "true");
  for (const name of ["backup on db-1", "postgres on db-1"]) {
    expect(screen.getByRole("group", { name })).toBeInTheDocument();
  }
});

test("a silence chosen in the list opens the host whose service's lane draws it", async () => {
  const silent = event({
    kind: "service_silent",
    at_ms: NOW - 3 * H,
    issue: issue(9, "archiver silent"),
    stream: { id: 9, name: "archiver" },
    spell: { ...SPELL, end_ms: null },
  });
  openTimeline({
    "GET /api/events": listBody([silent]),
    [`GET ${WINDOW}`]: windowOf([silent]),
  });
  await screen.findByRole("group", { name: "db-1" });
  expect(screen.queryByRole("group", { name: "archiver on db-1" })).toBeNull();
  fireEvent.click(
    await screen.findByRole("button", { name: /archiver on db-1 went silent/ }),
  );
  const lane = await screen.findByRole("group", { name: "archiver on db-1" });
  expect(within(lane).getByRole("button", { pressed: true })).toHaveClass(
    "t-silent",
  );
});

test("the arrow keys move between marks and lanes", async () => {
  openTimeline();
  const db = await screen.findByRole("group", { name: "db-1" });
  await sheetOf("Disk nearly full");
  const marks = within(db).getAllByRole("button");
  // One mark of a lane is in the tab order: the chosen one.
  expect(marks.filter((m) => m.tabIndex === 0)).toHaveLength(1);
  const chosen = marks.find((m) => m.tabIndex === 0);
  if (chosen === undefined) throw new Error("none in the tab order");
  chosen.focus();
  fireEvent.keyDown(chosen, { key: "ArrowRight" });
  expect(document.activeElement?.getAttribute("aria-label")).toBe(
    "Disk nearly full, postgres on db-1, 22:40",
  );
  fireEvent.keyDown(document.activeElement as Element, { key: "ArrowDown" });
  expect(document.activeElement?.getAttribute("aria-label")).toMatch(
    /Home Assistant Core updated/,
  );
});

test("the window is moved and zoomed in the address, and the read follows", async () => {
  const fetched = openTimeline(
    {
      "GET /api/events": listBody([BACKUP]),
      [`GET ${WINDOW}`]: windowOf([]),
    },
    "/timeline?range=7d",
  );
  await screen.findByText("Nothing happened on any host in this window.");
  const move = within(screen.getByRole("group", { name: "Move the lanes" }));
  // At its latest and its longest, those two are off, and do nothing.
  for (const name of ["Later", "Zoom out"]) {
    const button = move.getByRole("button", { name });
    expect(button).toHaveClass("round", "glass");
    expect(button).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(button);
  }
  expect(window.location.search).toBe("?range=7d");
  // With nothing chosen, zooming keeps the middle of the window.
  fireEvent.click(move.getByRole("button", { name: "Zoom in" }));
  expect(window.location.search).toBe(
    `?range=7d&span=72&to=${String(NOW - 48 * H)}`,
  );
  fireEvent.click(move.getByRole("button", { name: "Earlier" }));
  expect(window.location.search).toBe(
    `?range=7d&span=72&to=${String(NOW - 84 * H)}`,
  );
  await screen.findByText(/to Monday 10:47$/);
  expect(fetched.to(`GET ${WINDOW}`).at(-1)?.path).toContain(
    `to_ms=${String(NOW - 84 * H)}`,
  );
  // The list stays as it is.
  expect(fetched.to("GET /api/events")).toHaveLength(1);
});

test("a window that holds more than is drawn says so", async () => {
  openTimeline({ [`GET ${WINDOW}`]: windowBody(EVENING, { cut: true }) });
  await screen.findByText(
    "Not everything is drawn in this window. Zoom in, or read the list.",
  );
});

test("on a phone the lanes run down the page, a column for each host", async () => {
  stubWidth(390);
  // A week asked for on a wide window is a day on a phone.
  const fetched = openTimeline({}, "/timeline?span=168");
  expect(
    await screen.findByRole("group", { name: "files-1" }),
  ).toBeInTheDocument();
  expect(fetched.to(`GET ${WINDOW}`)).toHaveLength(1);
  expect(fetched.to(`GET ${WINDOW}`)[0]?.path).toContain(
    `from_ms=${String(NOW - 24 * H)}`,
  );
  expect(screen.queryByRole("button", { name: "Zoom in" })).toBeNull();
  expect(
    screen.getByRole("heading", { level: 1, name: "Every host on one clock" }),
  ).toBeInTheDocument();
  // A host's name opens it: its services become the columns.
  fireEvent.click(
    screen.getByRole("button", { name: "db-1: show its services" }),
  );
  expect(
    screen.getByRole("group", { name: "backup on db-1" }),
  ).toBeInTheDocument();
  expect(screen.queryByRole("group", { name: "files-1" })).toBeNull();
  fireEvent.click(
    within(screen.getByRole("group", { name: "backup on db-1" })).getByRole(
      "button",
    ),
  );
  expect(await sheetOf("Backup running far longer than usual")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "All hosts" }));
  expect(screen.getByRole("group", { name: "files-1" })).toBeInTheDocument();
  // Moving the day leaves the span a wide window has.
  fireEvent.click(screen.getByRole("button", { name: "Earlier" }));
  expect(window.location.search).toBe(`?span=168&to=${String(NOW - 12 * H)}`);
});

test("on a phone the sheet holds what was chosen, or the list and its key", async () => {
  stubWidth(390);
  openTimeline();
  const sheet = await sheetOf("Disk nearly full");
  // The least that tells it, and the rest on the owner's ask.
  expect(
    within(sheet).getByRole("link", { name: "Open the issue" }),
  ).toBeVisible();
  expect(within(sheet).queryByText("The data volume is at 94 %.")).toBeNull();
  fireEvent.click(
    within(sheet).getByRole("button", { name: "What else was going on" }),
  );
  expect(within(sheet).getByText("The data volume is at 94 %.")).toBeVisible();
  expect(
    within(sheet).getByRole("link", { name: "Read the logs from 19:05" }),
  ).toBeVisible();
  expect(
    within(sheet).getByRole("heading", { name: "Going on around 19:10" }),
  ).toBeVisible();
  fireEvent.click(
    within(sheet).getByRole("button", { name: "Back to the list" }),
  );
  const list = await sheetOf("What happened");
  expect(list).toHaveClass("tl-sheet", "glass");
  // The focus is where the owner left the list.
  expect(document.activeElement).toHaveTextContent(/New: Disk nearly full/);
  expect(within(list).getByRole("group", { name: "Range" })).toBeVisible();
  fireEvent.click(within(list).getByRole("button", { name: "Key" }));
  expect(within(await sheetOf("Key")).getByText("Maintenance")).toBeVisible();
  // What was pressed is gone, so what took its place has the focus.
  expect(screen.getByRole("region", { name: "Key" })).toHaveFocus();
  fireEvent.click(screen.getByRole("button", { name: "Back to the list" }));
  expect(screen.getByRole("region", { name: "What happened" })).toHaveFocus();
  fireEvent.click(
    within(await sheetOf("What happened")).getByRole("button", {
      name: /Home Assistant Core updated/,
    }),
  );
  expect(
    await sheetOf("Home Assistant Core updated 2026.11.0 → 2026.12.0"),
  ).toHaveFocus();
  expect(screen.queryByRole("region", { name: "What happened" })).toBeNull();
});

test("on a phone a range with nothing in it can still be changed", async () => {
  stubWidth(390);
  openTimeline({
    "GET /api/events": listBody([]),
    [`GET ${WINDOW}`]: windowOf([]),
  });
  const list = await sheetOf("What happened");
  await within(list).findByText("Nothing happened in this time.");
  fireEvent.click(within(list).getByRole("button", { name: "30 days" }));
  expect(window.location.search).toBe("?range=30d");
});

test("on a phone a row of another host brings back the hosts' columns", async () => {
  stubWidth(390);
  openTimeline(
    {
      "GET /api/events": listBody([DISK, UPDATE]),
    },
    "/timeline?host=1",
  );
  await screen.findByRole("group", { name: "postgres on db-1" });
  fireEvent.click(
    await screen.findByRole("button", { name: "Back to the list" }),
  );
  fireEvent.click(
    await screen.findByRole("button", { name: /Home Assistant Core updated/ }),
  );
  expect(
    within(
      await screen.findByRole("group", { name: "Home Assistant" }),
    ).getByRole("button", { pressed: true }),
  ).toBeInTheDocument();
});

test("on a phone Escape closes the key", async () => {
  stubWidth(390);
  openTimeline();
  fireEvent.click(
    await screen.findByRole("button", { name: "Back to the list" }),
  );
  fireEvent.click(
    within(await sheetOf("What happened")).getByRole("button", { name: "Key" }),
  );
  fireEvent.keyDown(document.body, { key: "Escape" });
  expect(screen.queryByRole("region", { name: "Key" })).toBeNull();
  expect(screen.getByRole("region", { name: "What happened" })).toHaveFocus();
});

test("on a phone a chosen mark that comes back leaves the services that were opened", async () => {
  stubWidth(390);
  const files = event({
    kind: "service_updated",
    at_ms: NOW - H,
    source: { id: 5, name: "files-1" },
    stream: { id: 11, name: "sync" },
    service: { image: null, from: "1", to: "2" },
  });
  openTimeline({
    [`GET ${WINDOW}`]: (call: { path: string }) => {
      const to = Number(new URLSearchParams(call.path).get("to_ms"));
      // It is the last hour's, so it is gone from an earlier window.
      return windowOf(to < NOW ? EVENING : [...EVENING, files])(call);
    },
  });
  const lane = await screen.findByRole("group", { name: "files-1" });
  fireEvent.click(within(lane).getByRole("button"));
  fireEvent.click(
    screen.getByRole("button", { name: "db-1: show its services" }),
  );
  await screen.findByRole("group", { name: "backup on db-1" });
  const later = screen.getByRole("button", { name: "Later" });
  fireEvent.click(screen.getByRole("button", { name: "Earlier" }));
  await vi.waitFor(() => {
    expect(later).not.toHaveAttribute("aria-disabled");
  });
  await screen.findByText(/to today 10:47$/);
  fireEvent.click(later);
  await screen.findByText(/to today 22:47$/);
  await new Promise((done) => setTimeout(done, 20));
  expect(
    screen.getByRole("group", { name: "backup on db-1" }),
  ).toBeInTheDocument();
});
