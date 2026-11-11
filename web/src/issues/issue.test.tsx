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
  authState,
  healthy,
  press,
  stubApi,
  type Reply,
} from "../test-helpers";

const MIN = 60_000;
const H = 60 * MIN;

type Body = Record<string, unknown>;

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
    flapping: false,
    during_learning: false,
    ...overrides,
  };
}

const NEWEST = new Date(2026, 10, 11, 14, 2, 17).getTime();

function detail(overrides: Body = {}): Body {
  const hour = Date.now() - (Date.now() % H);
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
        text: "info: publish to the bridge, token [redacted] sent",
      },
      { at_ms: NEWEST + 1_000, slot: "recent", text: "info: retrying" },
    ],
    hours: Array.from({ length: 24 }, (_, i) => ({
      hour_ms: hour - (23 - i) * H,
      count: i === 23 ? 5 : i === 22 ? 3 : 0,
    })),
    baseline_per_hour: 1 / 24,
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
        at_ms: Date.now() - 56 * MIN,
        kind: "image_changed",
        detail: { image: "example/app:2", container_id: "c2" },
      },
    ],
    assessment: null,
    ...overrides,
  };
}

// The one live region for results, present before any action.
async function result(text: string) {
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent(text);
  });
}

function open(
  body: Body | Reply | Reply[],
  extra: Parameters<typeof stubApi>[0] = {},
  path = "/issues/42",
) {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      signed_in: true,
      csrf: "token-session",
    }),
    "GET /api/settings/pipeline": {
      body: { values: { interval_seconds: 300 } },
    },
    "GET /api/issues/42": Array.isArray(body)
      ? body
      : typeof body.status === "number" || "body" in body
        ? body
        : { body },
    ...extra,
  });
  window.history.replaceState(null, "", path);
  render(<App />);
  return fetched;
}

test("shows the issue as the design lays it out", async () => {
  open(detail());
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: "Device not responding",
    }),
  ).toBeInTheDocument();
  expect(document.title).toBe("Device not responding · Panoptes");
  const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
  expect(within(crumbs).getByRole("link", { name: "Issues" })).toHaveAttribute(
    "href",
    "/issues",
  );
  expect(crumbs).toHaveTextContent("app");
  expect(screen.getAllByText("Worse")[0]).toHaveClass("badge", "att");
  expect(screen.getByText(/on nas/)).toHaveTextContent(
    "app on nas · first seen 3 Nov 09:12, 41 times since",
  );

  const assessment = screen.getByRole("region", { name: "Assessment" });
  expect(assessment).toHaveTextContent(
    "Not assessed. Panoptes assesses issues once a model is set up, in a later version.",
  );

  const occurrences = screen.getByRole("region", { name: "Occurrences" });
  const chart = within(occurrences).getByRole("img");
  expect(chart.querySelectorAll(".bar")).toHaveLength(24);
  expect(chart.getAttribute("aria-label")).toMatch(/5 in the last hour/);
  expect(chart.querySelectorAll(".bar.hot")).toHaveLength(2);
  expect(chart.querySelector(".baseline")).not.toBeNull();
  expect(occurrences).toHaveTextContent("against a usual about 1 a day");

  const samples = screen.getByRole("region", { name: "Samples" });
  expect(within(samples).getByText("redacted · 3 of 41")).toBeInTheDocument();
  expect(within(samples).getByText("First seen")).toBeInTheDocument();
  expect(within(samples).getByText("Most recent")).toBeInTheDocument();
  expect(within(samples).getByText("[redacted]")).toHaveClass("redacted");

  const details = screen.getByRole("region", { name: "Details" });
  expect(
    within(details).getByText("Occurrences").nextSibling,
  ).toHaveTextContent("41");
  expect(within(details).getByText("Level").nextSibling).toHaveTextContent(
    "Error",
  );
  expect(within(details).getByRole("link", { name: "app" })).toHaveAttribute(
    "href",
    "/logs?stream=11",
  );

  const changes = screen.getByRole("region", { name: "Related changes" });
  expect(changes).toHaveTextContent("Image changed");
  expect(changes).toHaveTextContent("example/app:2");

  const history = screen.getByRole("region", { name: "History" });
  const items = within(history).getAllByRole("listitem");
  expect(
    items.map((item) => item.firstChild?.nextSibling?.firstChild?.textContent),
  ).toEqual(["Got worse", "First seen"]);
});

test("mute for a day posts for_minutes 1440 and shows Muted until", async () => {
  const until = Date.now() + 1440 * MIN;
  const fetched = open(
    [
      { body: detail() },
      { body: detail({ muted: true, muted_until_ms: until }) },
    ],
    {
      "POST /api/issues/42/mute": {
        body: row({ muted: true, muted_until_ms: until }),
      },
    },
  );
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  const mute = screen.getByRole("button", { name: "Mute…" });
  expect(mute).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(mute);
  expect(mute).toHaveAttribute("aria-expanded", "true");
  const menu = screen.getByRole("group", { name: "Mute for" });
  expect(
    within(menu)
      .getAllByRole("button")
      .map((b) => b.textContent),
  ).toEqual(["1 hour", "1 day", "1 week", "Until I unmute"]);
  fireEvent.click(within(menu).getByRole("button", { name: "1 day" }));

  await result(`Muted until ${clock(until)}.`);
  const [call] = fetched.to("POST /api/issues/42/mute");
  expect(call?.body).toEqual({ for_minutes: 1440 });
  expect(call?.headers.get("X-CSRF-Token")).toBe("token-session");
  expect(screen.getByText(`Muted until ${clock(until)}`)).toHaveClass(
    "badge",
    "neu",
  );
  expect(screen.queryByRole("button", { name: "Mute…" })).toBeNull();
  expect(screen.getByRole("button", { name: "Unmute" })).toBeInTheDocument();
});

test("muted with no end says until you unmute, and unmute posts", async () => {
  const fetched = open(
    [
      { body: detail({ muted: true, muted_until_ms: null }) },
      { body: detail() },
    ],
    { "POST /api/issues/42/unmute": { body: row() } },
  );
  expect(await screen.findByText("Muted until you unmute")).toHaveClass(
    "badge",
    "neu",
  );
  press("Unmute");
  await result("Unmuted.");
  expect(fetched.to("POST /api/issues/42/unmute")).toHaveLength(1);
  expect(screen.getByRole("button", { name: "Mute…" })).toBeInTheDocument();
});

test("ignore asks to confirm, then posts and shows the result", async () => {
  const fetched = open(
    [{ body: detail() }, { body: detail({ status: "resolved" }) }],
    { "POST /api/issues/42/ignore": { body: row({ status: "resolved" }) } },
  );
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  press("Ignore this pattern");
  expect(fetched.to("POST /api/issues/42/ignore")).toHaveLength(0);
  const confirm = screen.getByRole("group", { name: "Ignore this pattern?" });
  expect(confirm).toHaveTextContent(/stops raising this pattern on app/);
  expect(confirm).toHaveTextContent(/resolves this issue/);
  fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));
  expect(
    screen.queryByRole("group", { name: "Ignore this pattern?" }),
  ).toBeNull();

  press("Ignore this pattern");
  fireEvent.click(screen.getByRole("button", { name: "Ignore the pattern" }));
  await result(
    "This pattern is ignored on app from now on, and the issue is resolved.",
  );
  expect(fetched.to("POST /api/issues/42/ignore")).toHaveLength(1);
  expect(screen.getAllByText("Resolved")[0]).toHaveClass("badge", "ok");
  expect(screen.queryByRole("button", { name: "Mark resolved" })).toBeNull();
});

test("an action the hub refuses shows its sentence", async () => {
  open(detail(), {
    "POST /api/issues/42/resolve": {
      status: 404,
      body: { detail: "No such issue." },
    },
  });
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  press("Mark resolved");
  expect(await screen.findByRole("alert")).toHaveTextContent("No such issue.");
});

test("mark resolved posts and says so", async () => {
  const fetched = open(
    [{ body: detail() }, { body: detail({ status: "resolved" }) }],
    {
      "POST /api/issues/42/resolve": { body: row({ status: "resolved" }) },
    },
  );
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  press("Mark resolved");
  await result("Marked resolved.");
  expect(fetched.to("POST /api/issues/42/resolve")).toHaveLength(1);
});

test("surrounding logs links to the sample's window", async () => {
  open(detail());
  const link = await screen.findByRole("link", { name: "Surrounding logs" });
  expect(link).toHaveAttribute(
    "href",
    `/logs?stream=11&from=${String(NEWEST + 1_000 - 5 * MIN)}&to=${String(NEWEST + 1_000 + 5 * MIN)}`,
  );
});

test("an observation has no pattern to ignore and no chart", async () => {
  open(
    detail({
      kind: "observation",
      title: "The container keeps restarting",
      hard_rule: true,
      status: "new",
      level: null,
      samples: [
        { at_ms: NEWEST, slot: "recent", text: "It restarted 5 times." },
      ],
    }),
  );
  await screen.findByRole("heading", {
    level: 1,
    name: "The container keeps restarting",
  });
  expect(screen.getByText("Serious")).toHaveClass("badge", "ser");
  expect(screen.getAllByText("New")[0]).toHaveClass("badge", "att");
  expect(
    screen.queryByRole("button", { name: "Ignore this pattern" }),
  ).toBeNull();
  expect(screen.queryByRole("region", { name: "Occurrences" })).toBeNull();
  expect(
    screen.getByRole("button", { name: "Mark resolved" }),
  ).toBeInTheDocument();
});

test("pins, flapping and learning show as words", async () => {
  open(detail({ pin: "ignore", flapping: true, during_learning: true }));
  expect(await screen.findByText("Pinned to ignore")).toHaveClass(
    "badge",
    "neu",
  );
  expect(screen.getByText("Keeps coming back")).toHaveClass("badge", "neu");
  expect(screen.getByText("Seen while learning")).toHaveClass("badge", "neu");
});

test("no model, spend or alert figures appear anywhere", async () => {
  open(detail());
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  const text = document.body.textContent;
  expect(text).not.toMatch(/spend|\$|alert sent|digest|written by/i);
  expect(text.match(/model/gi) ?? []).toHaveLength(1);
});

test("hostile text from the API renders as text and wraps", async () => {
  const hostile = "<script>alert(1)</script>";
  const long = `${hostile} ${"x".repeat(16 * 1024)}`;
  open(
    detail({
      title: hostile,
      stream: { id: 11, name: hostile },
      samples: [{ at_ms: NEWEST, slot: "recent", text: long }],
    }),
  );
  await screen.findByRole("heading", { level: 1, name: hostile });
  expect(document.querySelector("script")).toBeNull();
  const sample = document.querySelector("pre.sample");
  expect(sample?.textContent).toBe(long);
});

test("an unknown issue shows No such issue", async () => {
  open(
    detail(),
    {
      "GET /api/issues/9999": {
        status: 404,
        body: { detail: "No such issue." },
      },
    },
    "/issues/9999",
  );
  expect(
    await screen.findByRole("heading", { level: 1, name: "No such issue" }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("link", { name: "Go to the issues" }),
  ).toHaveAttribute("href", "/issues");
});

test("an issue the hub cannot read says so and can be read again", async () => {
  open([
    { status: 500, body: { detail: "The database is busy." } },
    { body: detail() },
  ]);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The database is busy.",
  );
  press("Try again");
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: "Device not responding",
    }),
  ).toBeInTheDocument();
});

test("the mute menu follows its button, takes the focus and gives it back", async () => {
  const until = Date.now() + 1440 * MIN;
  open(
    [
      { body: detail() },
      { body: detail({ muted: true, muted_until_ms: until }) },
    ],
    {
      "POST /api/issues/42/mute": {
        body: row({ muted: true, muted_until_ms: until }),
      },
    },
  );
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  const mute = screen.getByRole("button", { name: "Mute…" });
  mute.focus();
  fireEvent.click(mute);
  const menu = screen.getByRole("group", { name: "Mute for" });
  const ignore = screen.getByRole("button", { name: "Ignore this pattern" });
  // Next in the tab order after its button, before the rest of the row.
  expect(
    mute.compareDocumentPosition(menu) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(
    menu.compareDocumentPosition(ignore) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(within(menu).getByRole("button", { name: "1 hour" })).toHaveFocus();

  fireEvent.keyDown(document.activeElement as Element, { key: "Escape" });
  expect(screen.queryByRole("group", { name: "Mute for" })).toBeNull();
  expect(mute).toHaveFocus();

  // Escape from the button itself closes it too.
  fireEvent.click(mute);
  mute.focus();
  fireEvent.keyDown(mute, { key: "Escape" });
  expect(screen.queryByRole("group", { name: "Mute for" })).toBeNull();
  expect(mute).toHaveFocus();

  fireEvent.click(mute);
  fireEvent.click(screen.getByRole("button", { name: "1 day" }));
  await result("Muted until");
  await waitFor(() => {
    expect(screen.getByRole("button", { name: "Unmute" })).toHaveFocus();
  });
});

test("the ignore step takes the focus, closes on Escape and leaves it on the row", async () => {
  open([{ body: detail() }, { body: detail({ status: "resolved" }) }], {
    "POST /api/issues/42/ignore": { body: row({ status: "resolved" }) },
  });
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  const ignore = screen.getByRole("button", { name: "Ignore this pattern" });
  fireEvent.click(ignore);
  const confirm = screen.getByRole("group", { name: "Ignore this pattern?" });
  const resolve = screen.getByRole("button", { name: "Mark resolved" });
  expect(
    ignore.compareDocumentPosition(confirm) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(
    confirm.compareDocumentPosition(resolve) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(
    within(confirm).getByRole("heading", { name: "Ignore this pattern?" }),
  ).toHaveFocus();

  fireEvent.keyDown(document.activeElement as Element, { key: "Escape" });
  expect(
    screen.queryByRole("group", { name: "Ignore this pattern?" }),
  ).toBeNull();
  expect(ignore).toHaveFocus();

  fireEvent.click(ignore);
  fireEvent.click(screen.getByRole("button", { name: "Ignore the pattern" }));
  await result("is ignored");
  // The ignore and resolve buttons are gone, so the focus rests on Mute.
  await waitFor(() => {
    expect(screen.getByRole("button", { name: "Mute…" })).toHaveFocus();
  });
});

test("one live region holds the result, cleared when the next action starts", async () => {
  open(
    [
      { body: detail() },
      { body: detail({ muted: true, muted_until_ms: null }) },
    ],
    {
      "POST /api/issues/42/mute": {
        body: row({ muted: true, muted_until_ms: null }),
      },
      "POST /api/issues/42/unmute": {
        status: 500,
        body: { detail: "The database is busy." },
      },
    },
  );
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  const region = screen.getByRole("status");
  expect(region).toHaveAttribute("aria-live", "polite");
  expect(region).toHaveTextContent("");
  press("Mute…");
  press("Until I unmute");
  await result("Muted until you unmute.");
  press("Unmute");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The database is busy.",
  );
  expect(screen.getByRole("status")).toBe(region);
  expect(region).toHaveTextContent("");
});
