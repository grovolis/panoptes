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
import { clock } from "../format";
import { navigate } from "../router";
import css from "../style.css?raw";
import {
  authState,
  healthy,
  pinClock,
  press,
  selectsOutOfSystem,
  stubApi,
  type Reply,
} from "../test-helpers";

const MIN = 60_000;
const H = 60 * MIN;

type Body = Record<string, unknown>;

// The page shows times to the minute and dates without the year, which the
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
    flapping: false,
    during_learning: false,
    alert_sent_ms: null,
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
      {
        at_ms: Date.now() - 30 * MIN,
        kind: "updated",
        detail: { from: "2026.1.2", to: "<b>2026.2.0</b>" },
      },
      { at_ms: Date.now() - 20 * MIN, kind: "updated", detail: {} },
    ],
    first_logged_ms: new Date(2026, 10, 3, 9, 12, 41).getTime(),
    last_logged_ms: NEWEST + 1_000,
    assessment: null,
    related_issues: [],
    ...overrides,
  };
}

// The one live region for results, present before any action.
async function result(text: string) {
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent(text);
  });
}

// The line under the title: the state, since when, first seen and how often.
function line(): HTMLElement {
  const meta = document.querySelector<HTMLElement>(".page-head .meta");
  if (meta === null) throw new Error("No line under the title");
  return meta;
}

// What each entry of a history says, newest first.
function said(history: HTMLElement): (string | null)[] {
  return within(history)
    .getAllByRole("listitem")
    .map((item) => item.querySelector(".said")?.textContent ?? null);
}

function open(
  body: Body | Reply | Reply[],
  extra: Parameters<typeof stubApi>[0] = {},
  path = "/issues/42",
  state: unknown = null,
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
  window.history.replaceState(state, "", path);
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
  expect(crumbs.textContent).toBe("←Issues/nas/app");
  expect(within(line()).getByText("Worse")).toHaveClass("pill");
  // Since the newest change of state, here the escalation 50 minutes ago.
  expect(line()).toHaveTextContent(
    `Worse since ${clock(Date.now() - 50 * MIN)} First seen 3 Nov 09:12 41 times since`,
  );

  const assessment = screen.getByRole("region", { name: "Assessment" });
  expect(assessment).toHaveTextContent(
    "Not assessed yet. It is assessed when a run uses the model. See Model providers.",
  );

  const occurrences = screen.getByRole("region", { name: "Occurrences" });
  const chart = within(occurrences).getByRole("img");
  expect(chart.querySelectorAll(".bar")).toHaveLength(24);
  expect(chart.getAttribute("aria-label")).toMatch(/5 in the last hour/);
  expect(chart.querySelectorAll(".bar.hot")).toHaveLength(2);
  expect(chart.querySelector(".baseline")).not.toBeNull();
  expect(occurrences).toHaveTextContent("against a usual about 1 a day");

  const samples = screen.getByRole("region", { name: "Samples" });
  expect(
    within(samples).getByText("redacted on the hub, 3 of 41 kept"),
  ).toBeInTheDocument();
  // Each sample says when it was logged and why it was kept.
  expect(
    [...samples.querySelectorAll(".why")].map((why) => why.textContent),
  ).toEqual(["First seen", "Recent", "Most recent"]);
  expect(
    [...samples.querySelectorAll(".when time")].map((t) => t.textContent),
  ).toEqual([
    clock(new Date(2026, 10, 3, 9, 12, 41).getTime()),
    clock(NEWEST),
    clock(NEWEST + 1_000),
  ]);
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
  expect(within(details).getByRole("link", { name: "nas" })).toHaveAttribute(
    "href",
    "/hosts/1",
  );

  const changes = screen.getByRole("region", { name: "Related changes" });
  expect(changes).toHaveTextContent("Image changed");
  expect(changes).toHaveTextContent("example/app:2");
  expect(changes).toHaveTextContent("Updated from 2026.1.2 to <b>2026.2.0</b>");
  expect([...changes.querySelectorAll("b")].map((b) => b.textContent)).toEqual([
    "Image changed",
    "Updated from 2026.1.2 to <b>2026.2.0</b>",
    "Updated",
  ]);
  // A move that does not name both versions is still an update.
  expect(within(changes).getAllByText("Updated")).toHaveLength(1);

  const history = screen.getByRole("region", { name: "History" });
  expect(said(history)).toEqual(["Got worse", "First seen"]);
});

test("issue page shows After line", async () => {
  open(
    detail({
      maintenance: { id: 3, words: "the Docker upgrade on <i>alpha</i>" },
    }),
  );
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  const after = document.querySelector<HTMLElement>(".maint-after");
  expect(after).toHaveTextContent(
    "After the Docker upgrade on <i>alpha</i>. Show its issues",
  );
  expect(after?.querySelector("i")).toBeNull();
  expect(
    within(after as HTMLElement).getByRole("link", { name: "Show its issues" }),
  ).toHaveAttribute("href", "/issues?maintenance=3&group=none");
});

test("an issue no maintenance explains has no After line", async () => {
  open(detail({ maintenance: null }));
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  expect(document.querySelector(".maint-after")).toBeNull();
});

test("says when a backlog was logged beside when it was seen", async () => {
  const logged = new Date(2026, 9, 15, 22, 33).getTime();
  open(
    detail({
      first_seen_ms: new Date(2026, 9, 16, 10, 30).getTime(),
      last_seen_ms: new Date(2026, 9, 16, 10, 30).getTime(),
      count: 2,
      first_logged_ms: logged,
      last_logged_ms: logged + 7 * MIN,
    }),
  );
  await screen.findByRole("heading", { level: 1 });
  expect(line()).toHaveTextContent(
    "First logged 15 Oct 22:33 seen 2 times since",
  );
  const details = screen.getByRole("region", { name: "Details" });
  const value = (label: string) =>
    within(details).getByText(label).nextSibling?.textContent;
  expect(value("First logged")).toBe("15 Oct 22:33");
  expect(value("Last logged")).toBe("15 Oct 22:40");
  expect(value("First seen")).toBe("16 Oct 10:30");
  expect(value("Last seen")).toBe("16 Oct 10:30");
});

test("an issue with no samples shows only when it was seen", async () => {
  open(
    detail({
      kind: "observation",
      stream: null,
      samples: [],
      first_logged_ms: null,
      last_logged_ms: null,
    }),
  );
  await screen.findByRole("heading", { level: 1 });
  const details = screen.getByRole("region", { name: "Details" });
  expect(within(details).queryByText("First logged")).toBeNull();
  expect(within(details).queryByText("Last logged")).toBeNull();
  expect(within(details).getByText("First seen")).toBeInTheDocument();
  expect(within(details).getByText("Last seen")).toBeInTheDocument();
  expect(line()).toHaveTextContent("First seen 3 Nov 09:12 41 times since");
  const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
  expect(crumbs.textContent).toBe("←Issues/nas");
});

test("issue history marks alert sent", async () => {
  const sent = new Date().setHours(13, 13, 0, 0);
  open(
    detail({
      alert_sent_ms: sent,
      events: [
        { at_ms: sent, type: "alert_sent", detail: { notification_id: 3 } },
        { at_ms: Date.now() - 50 * MIN, type: "escalated", detail: {} },
      ],
    }),
  );
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  // The tag sits with the status, as the design has it, and is no state.
  const tag = screen.getByText("Alert sent 13:13");
  expect(tag).toHaveClass("fact", "sent");
  expect(tag.querySelector(".mark")).toBeNull();
  const history = screen.getByRole("region", { name: "History" });
  const [alerted, worse] = within(history).getAllByRole("listitem");
  expect(alerted).toHaveTextContent("Alert sent");
  // A finished step is a filled dot; a worsening is the worse mark.
  expect(alerted?.querySelector(".mark")).toHaveClass("done");
  expect(worse?.querySelector(".mark")).toHaveClass("worse");
});

test("a pin in the history is named as the severity choices name it", async () => {
  open(
    detail({
      events: [
        {
          at_ms: Date.now() - 5 * MIN,
          type: "pinned",
          detail: { pin: "alert" },
        },
        {
          at_ms: Date.now() - 9 * MIN,
          type: "pinned",
          detail: { pin: "digest" },
        },
      ],
    }),
  );
  const history = await screen.findByRole("region", { name: "History" });
  const [alert, digest] = within(history).getAllByRole("listitem");
  expect(alert).toHaveTextContent("Pinned to Always alert");
  expect(digest).toHaveTextContent("Pinned to Digest only");
});

test("an assistant's note and acknowledgement name its token, as text", async () => {
  const name = "<b>Laptop</b> agent";
  const note = "<img src=x onerror=alert(1)> Disk is full.";
  open(
    detail({
      events: [
        {
          at_ms: Date.now() - 2 * MIN,
          type: "noted",
          detail: { by: "assistant", grant: 4, name, key: "k", text: note },
        },
        {
          at_ms: Date.now() - 3 * MIN,
          type: "acknowledged",
          detail: { by: "assistant", grant: 4, name, episode: 1 },
        },
        {
          at_ms: Date.now() - 4 * MIN,
          type: "noted",
          detail: { by: "assistant", text: "From a token since deleted." },
        },
      ],
    }),
  );
  const history = await screen.findByRole("region", { name: "History" });
  const [noted, acked, unnamed] = within(history).getAllByRole("listitem");
  expect(noted).toHaveTextContent(`Noted through ${name}`);
  expect(noted?.querySelector("q.why")?.textContent).toBe(note);
  expect(acked).toHaveTextContent(`Acknowledged through ${name}`);
  expect(unnamed).toHaveTextContent("Noted through an assistant");
  expect(history.querySelector("b, img")).toBeNull();
});

test("an issue without a sent alert has no tag", async () => {
  open(detail());
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  expect(screen.queryByText(/Alert sent/)).toBeNull();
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
  expect(screen.getByText(`Muted until ${clock(until)}`)).toHaveClass("fact");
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
  expect(await screen.findByText("Muted until you unmute")).toHaveClass("fact");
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
  press("Ignore this pattern…");
  expect(fetched.to("POST /api/issues/42/ignore")).toHaveLength(0);
  const confirm = screen.getByRole("group", { name: "Ignore this pattern?" });
  expect(confirm).toHaveTextContent(/stops raising this pattern on app/);
  expect(confirm).toHaveTextContent(/resolves this issue/);
  fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));
  expect(
    screen.queryByRole("group", { name: "Ignore this pattern?" }),
  ).toBeNull();

  press("Ignore this pattern…");
  fireEvent.click(screen.getByRole("button", { name: "Ignore the pattern" }));
  await result(
    "This pattern is ignored on app from now on, and the issue is resolved.",
  );
  expect(fetched.to("POST /api/issues/42/ignore")).toHaveLength(1);
  expect(within(line()).getByText("Resolved")).toHaveClass("pill", "done");
  expect(screen.queryByRole("button", { name: "Resolve" })).toBeNull();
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
  press("Resolve");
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
  press("Resolve");
  await result("Resolved.");
  expect(fetched.to("POST /api/issues/42/resolve")).toHaveLength(1);
});

test("surrounding logs links to the sample's window", async () => {
  open(detail());
  const link = await screen.findByRole("link", { name: "Surrounding logs" });
  expect(link).toHaveClass("go");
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
  // A hard rule's state is red whatever its status; the fact names why.
  expect(screen.getByText("Serious")).toHaveClass("fact");
  expect(within(line()).getByText("New")).toHaveClass("pill", "down");
  // A new issue entered its state when it was first seen, said once.
  expect(line()).toHaveTextContent(
    /^New First seen 3 Nov 09:12 41 times since Serious$/,
  );
  expect(
    screen.queryByRole("button", { name: "Ignore this pattern…" }),
  ).toBeNull();
  expect(screen.queryByRole("region", { name: "Occurrences" })).toBeNull();
  expect(screen.getByRole("button", { name: "Resolve" })).toBeInTheDocument();
});

const VERDICT = {
  summary: "The hallway sensor stopped answering five times.",
  cause: "The image changed shortly before.",
  next_step: "Check the sensor's battery.",
  by: "model",
  model: "claude-haiku-5-5",
  note: null,
  at_ms: new Date(2026, 10, 3, 9, 30).getTime(),
  model_severity: "alert",
  base: "digest",
};

function assessed(overrides: Body = {}, issue: Body = {}) {
  return detail({
    severity: "alert",
    assessment: { ...VERDICT, ...overrides },
    ...issue,
  });
}

test("shows the verdict and who decided it", async () => {
  open(assessed());
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(within(panel).getByText("Alert")).toHaveClass("fact");
  expect(
    within(panel).getByText("What happened").nextSibling,
  ).toHaveTextContent("The hallway sensor stopped answering five times.");
  expect(within(panel).getByText("Cause").nextSibling).toHaveTextContent(
    "The image changed shortly before.",
  );
  const next = within(panel).getByText("Next step");
  expect(next.nextSibling).toHaveTextContent("Check the sensor's battery.");
  expect(next.closest("div")).toHaveClass("next");
  // Who wrote it ends the panel, as its byline.
  expect(panel.querySelector(".byline")).toHaveTextContent(
    `Assessed by claude-haiku-5-5 ${clock(VERDICT.at_ms)}.`,
  );
  expect(panel).not.toHaveTextContent("Not assessed yet");
  expect(panel).not.toHaveTextContent("It changed since");
});

test("a digest or ignore verdict is a fact like any other", async () => {
  open(assessed({}, { severity: "digest" }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(within(panel).getByText("Digest")).toHaveClass("fact");
});

test("an ignore verdict is called Noise, not the Ignore action", async () => {
  open(assessed({}, { severity: "ignore" }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(within(panel).getByText("Noise")).toHaveClass("fact");
});

test("renders verdict as text", async () => {
  const hostile = "<img src=x onerror=alert(1)>";
  open(assessed({ summary: hostile, cause: hostile, note: hostile }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(within(panel).getAllByText(hostile).length).toBeGreaterThan(0);
  expect(document.querySelector("img")).toBeNull();
});

test("says a template wrote it", async () => {
  open(
    assessed({
      by: "template",
      model: null,
      cause: null,
      next_step: null,
      note: null,
    }),
  );
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(panel).toHaveTextContent(
    `Written by Panoptes from a fixed template, since the model was not asked. ${clock(VERDICT.at_ms)}.`,
  );
  expect(within(panel).queryByText("Cause")).toBeNull();
  expect(within(panel).queryByText("Next step")).toBeNull();
});

test("shows no next step box when the verdict has none", async () => {
  open(assessed({ next_step: null }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(within(panel).getByText("Cause")).toBeInTheDocument();
  expect(within(panel).queryByText("Next step")).toBeNull();
  expect(panel.querySelector(".next")).toBeNull();
});

test("shows no next step box when the next step is only spaces", async () => {
  open(assessed({ next_step: "  " }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(within(panel).queryByText("Next step")).toBeNull();
});

test("says a rule decided it, with its note", async () => {
  open(assessed({ by: "rule", model: null, note: "A hard rule applies." }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(panel).toHaveTextContent("Decided by a rule. A hard rule applies.");
});

test("says the owner's pin decided it", async () => {
  open(assessed({ by: "owner", model: null }, { pin: "alert" }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(panel).toHaveTextContent(
    `Decided by your pin. ${clock(VERDICT.at_ms)}.`,
  );
});

test("shows the fallback note", async () => {
  open(
    assessed({
      by: "fallback",
      model: null,
      note: null,
    }),
  );
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(panel).toHaveTextContent(
    "The assessment failed, so this was put in the digest.",
  );
  expect(panel.textContent.match(/assessment failed/g)).toHaveLength(1);
});

test("a note follows a model verdict as its own line", async () => {
  open(assessed({ note: "The reply was cut short." }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(panel).toHaveTextContent("The reply was cut short.");
});

test("says it changed since the assessment", async () => {
  open(assessed({}, { severity: null, status: "returned" }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(panel).toHaveTextContent(
    "It changed since this assessment, which the next run will make again.",
  );
  expect(within(panel).getByText("What happened")).toBeInTheDocument();
  expect(within(panel).queryByText("Alert")).toBeNull();
});

test("says not assessed yet and links to model settings", async () => {
  open(detail({ severity: null }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(panel).toHaveTextContent(
    "Not assessed yet. It is assessed when a run uses the model. See Model providers.",
  );
  expect(
    within(panel).getByRole("link", { name: "Model providers" }),
  ).toHaveAttribute("href", "/settings/model");
});

test("pins the issue and reloads it", async () => {
  const fetched = open(
    [{ body: detail() }, { body: assessed({ by: "owner" }, { pin: "alert" }) }],
    { "POST /api/issues/42/pin": { body: row({ pin: "alert" }) } },
  );
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  const pin = screen.getByLabelText("Severity for this issue");
  expect(
    within(pin)
      .getAllByRole("option")
      .map((o) => o.textContent),
  ).toEqual(["As assessed", "Always alert", "Digest only", "Noise"]);
  expect(pin).toHaveValue("");
  expect(document.querySelectorAll("select.select").length).toBeGreaterThan(0);
  expect(selectsOutOfSystem()).toEqual([]);
  fireEvent.change(pin, { target: { value: "alert" } });
  await result("Pinned to Always alert.");
  const [call] = fetched.to("POST /api/issues/42/pin");
  expect(call?.body).toEqual({ pin: "alert" });
  expect(call?.headers.get("X-CSRF-Token")).toBe("token-session");
  await waitFor(() => {
    expect(fetched.to("GET /api/issues/42")).toHaveLength(2);
  });
  expect(screen.getByLabelText("Severity for this issue")).toHaveValue("alert");
});

test("a pin chosen while another is being sent is not shown", async () => {
  const fetched = open(detail(), {
    "POST /api/issues/42/pin": { hang: true },
  });
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  const pin = screen.getByLabelText("Severity for this issue");
  fireEvent.change(pin, { target: { value: "alert" } });
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/42/pin")).toHaveLength(1);
  });
  fireEvent.change(screen.getByLabelText("Severity for this issue"), {
    target: { value: "digest" },
  });
  expect(screen.getByLabelText("Severity for this issue")).toHaveValue("");
  expect(fetched.to("POST /api/issues/42/pin")).toHaveLength(1);
});

test("removing the pin sends null and says so", async () => {
  const fetched = open(detail({ pin: "digest" }), {
    "POST /api/issues/42/pin": { body: row({ pin: null }) },
  });
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  const pin = screen.getByLabelText("Severity for this issue");
  expect(pin).toHaveValue("digest");
  fireEvent.change(pin, { target: { value: "" } });
  await result("Pin removed.");
  expect(fetched.to("POST /api/issues/42/pin")[0]?.body).toEqual({ pin: null });
});

test("pins the stream", async () => {
  const fetched = open(
    [{ body: detail() }, { body: detail({ stream_pin: "ignore" }) }],
    { "POST /api/streams/11/pin": { body: { id: 11, pin: "ignore" } } },
  );
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  const details = screen.getByRole("region", { name: "Details" });
  expect(details).toHaveTextContent(
    "The issue's own choice wins over the stream's.",
  );
  fireEvent.change(
    within(details).getByLabelText("Severity for everything on app"),
    {
      target: { value: "ignore" },
    },
  );
  await result("Pinned to Noise.");
  expect(fetched.to("POST /api/streams/11/pin")[0]?.body).toEqual({
    pin: "ignore",
  });
  await waitFor(() => {
    expect(fetched.to("GET /api/issues/42")).toHaveLength(2);
  });
  expect(
    within(details).getByLabelText("Severity for everything on app"),
  ).toHaveValue("ignore");
});

const SUGGESTION_NOTE =
  "Set from a suggestion you accepted. It applies to log issues only: container and host problems keep their own severity.";

test("a stream pin from a suggestion says so", async () => {
  open(detail({ stream_pin: "digest", stream_pin_origin: "suggestion" }));
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  const details = screen.getByRole("region", { name: "Details" });
  expect(details).toHaveTextContent(SUGGESTION_NOTE);
  expect(
    within(details).getByLabelText("Severity for everything on app"),
  ).toHaveAccessibleDescription(new RegExp(SUGGESTION_NOTE));
});

test("a stream pin the owner set has no note", async () => {
  open(detail({ stream_pin: "digest", stream_pin_origin: "owner" }));
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  expect(screen.queryByText(/a suggestion you accepted/)).toBeNull();
});

test("pinning the stream by hand replaces the suggestion's note", async () => {
  open(
    [
      {
        body: detail({ stream_pin: "digest", stream_pin_origin: "suggestion" }),
      },
      { body: detail({ stream_pin: "ignore", stream_pin_origin: "owner" }) },
    ],
    { "POST /api/streams/11/pin": { body: { id: 11, pin: "ignore" } } },
  );
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  expect(screen.getByText(new RegExp(SUGGESTION_NOTE))).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Severity for everything on app"), {
    target: { value: "ignore" },
  });
  await result("Pinned to Noise.");
  expect(screen.queryByText(/a suggestion you accepted/)).toBeNull();
});

test("an issue without a stream has no stream pin", async () => {
  open(detail({ stream: null, kind: "observation" }));
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  expect(screen.queryByLabelText(/Severity for everything/)).toBeNull();
  expect(screen.getByLabelText("Severity for this issue")).toBeInTheDocument();
});

test("a pin the hub refuses shows its sentence", async () => {
  open(detail(), {
    "POST /api/issues/42/pin": {
      status: 500,
      body: { detail: "The database is busy." },
    },
  });
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  fireEvent.change(screen.getByLabelText("Severity for this issue"), {
    target: { value: "ignore" },
  });
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The database is busy.",
  );
});

test("pins, flapping and learning show as words", async () => {
  open(detail({ pin: "ignore", flapping: true, during_learning: true }));
  expect(await screen.findByText("Pinned to Noise")).toHaveClass("fact");
  expect(screen.getByText("Keeps coming back")).toHaveClass("fact");
  // Learning is a part of the line under the title, with its icon, not a tag.
  const learning = screen.getByText("Seen while learning");
  expect(learning).not.toHaveClass("fact");
  expect(learning.querySelector("svg.icon")).not.toBeNull();
});

test("no model, spend or alert figures appear anywhere", async () => {
  open(detail());
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  const text = document.body.textContent;
  expect(text).not.toMatch(/spend|\$|alert sent/i);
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
  const sample = document.querySelector("pre.sample .txt");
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
  const ignore = screen.getByRole("button", { name: "Ignore this pattern…" });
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
  const ignore = screen.getByRole("button", { name: "Ignore this pattern…" });
  fireEvent.click(ignore);
  const confirm = screen.getByRole("group", { name: "Ignore this pattern?" });
  const logs = screen.getByRole("link", { name: "Surrounding logs" });
  // In the row, next in the tab order after its button, before the link.
  expect(confirm.closest(".issue-actions")).not.toBeNull();
  expect(
    ignore.compareDocumentPosition(confirm) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(
    confirm.compareDocumentPosition(logs) & Node.DOCUMENT_POSITION_FOLLOWING,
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

test("issue history says when a mute began and ended", async () => {
  const until = new Date().setHours(13, 2, 0, 0);
  open(
    detail({
      events: [
        {
          at_ms: Date.now() - 5 * MIN,
          type: "unmuted",
          detail: { by: "owner" },
        },
        {
          at_ms: Date.now() - 20 * MIN,
          type: "muted",
          detail: { by: "owner", until_ms: until },
        },
        {
          at_ms: Date.now() - 40 * MIN,
          type: "muted",
          detail: { by: "owner", until_ms: 2 ** 63 - 1 },
        },
      ],
    }),
  );
  await screen.findByRole("heading", { level: 1 });
  const history = screen.getByRole("region", { name: "History" });
  expect(said(history)).toEqual([
    "Unmuted",
    "Muted until 13:02",
    "Muted until you unmute",
  ]);
});

test("the crumbs lead to the issues and to the issue's host", async () => {
  open(detail());
  await screen.findByRole("heading", { level: 1 });
  const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
  expect(within(crumbs).getByRole("link", { name: "nas" })).toHaveAttribute(
    "href",
    "/hosts/1",
  );
  // The stream is where the issue is, not a link of the crumbs.
  expect(within(crumbs).queryByRole("link", { name: "app" })).toBeNull();
  expect(within(crumbs).getByText("app")).toHaveClass("here");
});

test("the two severity choices say what each applies to", async () => {
  open(detail());
  await screen.findByRole("heading", { level: 1 });
  const details = screen.getByRole("region", { name: "Details" });
  expect(
    within(details).getByLabelText("Severity for this issue"),
  ).toBeInTheDocument();
  expect(
    within(details).getByLabelText("Severity for everything on app"),
  ).toBeInTheDocument();
  expect(screen.queryByLabelText("Pin")).toBeNull();
  expect(screen.queryByLabelText("Stream pin")).toBeNull();
  const labels = [...document.querySelectorAll("label")].map(
    (label) => label.textContent,
  );
  expect(labels).toEqual([
    "Severity for this issue",
    "Severity for everything on app",
  ]);
});

test("no action of the issue is a filled button", async () => {
  open(detail());
  await screen.findByRole("heading", { level: 1 });
  for (const name of ["Mute…", "Ignore this pattern…", "Resolve"]) {
    expect(screen.getByRole("button", { name })).not.toHaveClass("primary");
  }
  expect(document.querySelector(".issue-actions .btn.primary")).toBeNull();
});

test("unmute is not a filled button either", async () => {
  open(detail({ muted: true, muted_until_ms: null }));
  const unmute = await screen.findByRole("button", { name: "Unmute" });
  expect(unmute).not.toHaveClass("primary");
});

test("surrounding logs is a link, not a button", async () => {
  open(detail());
  const link = await screen.findByRole("link", { name: "Surrounding logs" });
  expect(link.tagName).toBe("A");
  expect(link).not.toHaveClass("btn");
});

test("without a usual rate no hour is hot and no baseline is drawn", async () => {
  open(detail({ baseline_per_hour: null }));
  const occurrences = await screen.findByRole("region", {
    name: "Occurrences",
  });
  const chart = within(occurrences).getByRole("img");
  expect(chart.querySelectorAll(".bar")).toHaveLength(24);
  expect(chart.querySelectorAll(".bar.hot")).toHaveLength(0);
  expect(chart.querySelector(".baseline")).toBeNull();
  expect(occurrences).toHaveTextContent(
    "5 in the last hour. No usual rate is known yet.",
  );
});

test("the next step is marked strong", async () => {
  open(assessed());
  const panel = await screen.findByRole("region", { name: "Assessment" });
  const next = within(panel).getByText("Next step").nextElementSibling;
  expect(next?.querySelector("strong")).toHaveTextContent(
    "Check the sensor's battery.",
  );
  const happened = within(panel).getByText("What happened").nextElementSibling;
  expect(happened?.querySelector("strong")).toBeNull();
});

test("the issue page sets its prose, chips and secondary text to the design's sizes", () => {
  const block = (selector: string) => {
    const start = css.indexOf(`\n${selector} {`);
    return start < 0 ? "" : css.slice(start, css.indexOf("}", start));
  };
  // The assessment reads at 16 px over at most 68 characters.
  expect(block(".issue-page .assess dd")).toContain("font-size: 16px;");
  expect(block(".issue-page .assess dd")).toContain("max-width: 68ch;");
  // A redaction stands out from the sample text around it: the text is on
  // the code block's wash, the chip on a card's white inside a control's
  // border.
  expect(block(".issue-page .sample")).not.toContain("background");
  expect(block(".issue-page .redacted")).toContain(
    "background: var(--surface);",
  );
  expect(block(".issue-page .redacted")).toContain(
    "border: 1px solid var(--edge);",
  );
  for (const selector of [
    ".issue-page .provenance",
    ".issue-page .history time",
    ".issue-page .changes time",
  ]) {
    expect(block(selector)).toContain("font-size: 13px;");
  }
  // A long title of one word breaks inside itself, and the head's columns
  // let it.
  expect(block(".page-head h1")).toContain("overflow-wrap: anywhere;");
  expect(block(".issue-head > *")).toContain("min-width: 0;");
});

test("the actions read Resolve, Mute…, Ignore this pattern…, then Surrounding logs", async () => {
  open(detail());
  await screen.findByRole("heading", { level: 1 });
  const row = document.querySelector(".issue-actions > .actions");
  expect([...(row?.children ?? [])].map((child) => child.textContent)).toEqual([
    "Resolve",
    "Mute…",
    "Ignore this pattern…",
    "Surrounding logs",
  ]);
});

test("once Resolve has gone, the focus rests on Mute", async () => {
  open([{ body: detail() }, { body: detail({ status: "resolved" }) }], {
    "POST /api/issues/42/resolve": { body: row({ status: "resolved" }) },
  });
  const resolve = await screen.findByRole("button", { name: "Resolve" });
  resolve.focus();
  fireEvent.click(resolve);
  await result("Resolved.");
  await waitFor(() => {
    expect(screen.getByRole("button", { name: "Mute…" })).toHaveFocus();
  });
  expect(screen.queryByRole("button", { name: "Resolve" })).toBeNull();
});

test("a severity choice waits while an action is being sent", async () => {
  const fetched = open(detail(), {
    "POST /api/issues/42/resolve": { hang: true },
  });
  await screen.findByRole("heading", { level: 1 });
  press("Resolve");
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/42/resolve")).toHaveLength(1);
  });
  const pin = screen.getByLabelText("Severity for this issue");
  const streamPin = screen.getByLabelText("Severity for everything on app");
  expect(pin).toHaveAttribute("aria-disabled", "true");
  expect(streamPin).toHaveAttribute("aria-disabled", "true");
  fireEvent.change(pin, { target: { value: "alert" } });
  fireEvent.change(streamPin, { target: { value: "ignore" } });
  expect(pin).toHaveValue("");
  expect(streamPin).toHaveValue("");
  expect(fetched.to("POST /api/issues/42/pin")).toHaveLength(0);
  expect(fetched.to("POST /api/streams/11/pin")).toHaveLength(0);
});

test("an action waits while a severity choice is being sent", async () => {
  const fetched = open(detail(), {
    "POST /api/issues/42/pin": { hang: true },
  });
  await screen.findByRole("heading", { level: 1 });
  fireEvent.change(screen.getByLabelText("Severity for this issue"), {
    target: { value: "alert" },
  });
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/42/pin")).toHaveLength(1);
  });
  for (const name of ["Resolve", "Mute…", "Ignore this pattern…"]) {
    expect(screen.getByRole("button", { name })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
  }
  press("Resolve");
  press("Mute…");
  press("Ignore this pattern…");
  expect(fetched.to("POST /api/issues/42/resolve")).toHaveLength(0);
  expect(screen.queryByRole("group", { name: "Mute for" })).toBeNull();
  expect(
    screen.queryByRole("group", { name: "Ignore this pattern?" }),
  ).toBeNull();
});

test("choosing a severity closes an open mute menu or ignore step", async () => {
  open(
    [
      { body: detail() },
      { body: detail({ pin: "alert" }) },
      { body: detail() },
    ],
    {
      "POST /api/issues/42/pin": [
        { body: row({ pin: "alert" }) },
        { body: row({ pin: null }) },
      ],
    },
  );
  await screen.findByRole("heading", { level: 1 });
  press("Mute…");
  expect(screen.getByRole("group", { name: "Mute for" })).toBeInTheDocument();
  const pin = screen.getByLabelText("Severity for this issue");
  pin.focus();
  fireEvent.change(pin, { target: { value: "alert" } });
  expect(screen.queryByRole("group", { name: "Mute for" })).toBeNull();
  // The choice keeps the focus; the menu closing does not take it.
  expect(pin).toHaveFocus();
  await result("Pinned to Always alert.");

  press("Ignore this pattern…");
  expect(
    screen.getByRole("group", { name: "Ignore this pattern?" }),
  ).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Severity for this issue"), {
    target: { value: "" },
  });
  expect(
    screen.queryByRole("group", { name: "Ignore this pattern?" }),
  ).toBeNull();
  await result("Pin removed.");
});

test("an action the hub refuses leaves the focus on its button", async () => {
  open(detail(), {
    "POST /api/issues/42/resolve": {
      status: 409,
      body: { detail: "The issue changed meanwhile." },
    },
  });
  const resolve = await screen.findByRole("button", { name: "Resolve" });
  resolve.focus();
  fireEvent.click(resolve);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The issue changed meanwhile.",
  );
  expect(screen.getByRole("button", { name: "Resolve" })).toHaveFocus();
});

test("the focus stays on a severity choice once its pin has settled", async () => {
  const fetched = open(
    [{ body: detail() }, { body: detail({ pin: "digest" }) }],
    { "POST /api/issues/42/pin": { body: row({ pin: "digest" }) } },
  );
  const pin = await screen.findByLabelText("Severity for this issue");
  pin.focus();
  fireEvent.change(pin, { target: { value: "digest" } });
  await result("Pinned to Digest only.");
  await waitFor(() => {
    expect(fetched.to("GET /api/issues/42")).toHaveLength(2);
  });
  await waitFor(() => {
    expect(screen.getByLabelText("Severity for this issue")).toHaveValue(
      "digest",
    );
  });
  expect(screen.getByLabelText("Severity for this issue")).toHaveFocus();
});

test("an action that settles after the owner moved to another issue changes nothing there", async () => {
  const fetched = open(detail(), {
    "GET /api/issues/43": {
      body: detail({ id: 43, title: "Another problem" }),
    },
  });
  // The resolve of issue 42 is held until the owner is on issue 43.
  let settle: (response: Response) => void = () => undefined;
  const stubbed = globalThis.fetch;
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => {
    if (input === "/api/issues/42/resolve") {
      return new Promise<Response>((resolve) => {
        settle = resolve;
      });
    }
    return stubbed(input, init);
  });
  await screen.findByRole("heading", {
    level: 1,
    name: "Device not responding",
  });
  press("Resolve");
  navigate("/issues/43");
  expect(
    await screen.findByRole("heading", { level: 1, name: "Another problem" }),
  ).toBeInTheDocument();
  settle(
    new Response(JSON.stringify(row({ status: "resolved" })), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }),
  );
  await new Promise((done) => setTimeout(done, 20));
  expect(
    screen.getByRole("heading", { level: 1, name: "Another problem" }),
  ).toBeInTheDocument();
  expect(screen.queryByText("Resolved.")).toBeNull();
  // Issue 42 is not read again over the page of issue 43.
  expect(fetched.to("GET /api/issues/42")).toHaveLength(1);
});

const TOKENS_TITLE = "WARN ExchangeManager [server-<n>-<hex>] unknown session";

test("the title is a pattern, with its varying parts as chips", async () => {
  open(detail({ title: TOKENS_TITLE }));
  const heading = await screen.findByRole("heading", { level: 1 });
  expect(
    [...heading.querySelectorAll(".tok")].map((tok) => tok.textContent),
  ).toEqual(["n", "hex"]);
  // The tab keeps the raw title.
  expect(document.title).toBe(`${TOKENS_TITLE} · Panoptes`);
});

test("the state is a pill, amber until the issue is resolved", async () => {
  open(detail({ status: "new" }));
  await screen.findByRole("heading", { level: 1 });
  const pill = within(line()).getByText("New");
  expect(pill).toHaveClass("pill");
  expect(pill).not.toHaveClass("done", "down");
  expect(pill.querySelector("i")).not.toBeNull();
});

test("a resolved issue's pill is quiet", async () => {
  open(detail({ status: "resolved" }));
  await screen.findByRole("heading", { level: 1 });
  expect(within(line()).getByText("Resolved")).toHaveClass("pill", "done");
});

test("the pill is red for a hard rule", async () => {
  open(detail({ status: "worse", hard_rule: true }));
  await screen.findByRole("heading", { level: 1 });
  expect(within(line()).getByText("Worse")).toHaveClass("pill", "down");
});

test("first seen, the count and learning sit on one line, each with its icon", async () => {
  open(detail({ during_learning: true }));
  await screen.findByRole("heading", { level: 1 });
  const items = [...line().querySelectorAll(".meta-item")];
  expect(items.map((item) => item.textContent)).toEqual([
    "First seen 3 Nov 09:12",
    "41 times since",
    "Seen while learning",
  ]);
  for (const item of items) {
    expect(item.querySelector("svg.icon")).not.toBeNull();
  }
});

test("the actions carry their icons", async () => {
  open(detail());
  await screen.findByRole("heading", { level: 1 });
  for (const name of ["Resolve", "Mute…", "Ignore this pattern…"]) {
    const button = screen.getByRole("button", { name });
    expect(button.querySelector("svg.icon"), name).not.toBeNull();
  }
});

// What the toaster holds: one message, which the page's own live region
// already announces, so a screen reader does not hear it twice.
function toasted(): HTMLElement {
  const toast = document.querySelector<HTMLElement>(".toaster .toast");
  if (toast === null) throw new Error("No toast is shown");
  return toast;
}

test("a result is raised as a toast with the sentence the live region says", async () => {
  open([{ body: detail() }, { body: detail({ status: "resolved" }) }], {
    "POST /api/issues/42/resolve": { body: row({ status: "resolved" }) },
  });
  await screen.findByRole("heading", { level: 1 });
  expect(document.querySelector(".toaster .toast")).toBeNull();
  press("Resolve");
  await result("Resolved.");
  expect(toasted()).toHaveTextContent("Resolved.");
  // The live region announces it, so the toast's words are hidden from a
  // screen reader.
  expect(toasted().querySelector("span")).toHaveAttribute(
    "aria-hidden",
    "true",
  );
});

test("a resolve is taken back by the toast's Undo", async () => {
  const fetched = open(
    [
      { body: detail() },
      { body: detail({ status: "resolved" }) },
      { body: detail() },
    ],
    {
      "POST /api/issues/42/resolve": { body: row({ status: "resolved" }) },
      "POST /api/issues/42/reopen": {
        body: { ...row({ status: "open" }), changed: true },
      },
    },
  );
  await screen.findByRole("heading", { level: 1 });
  press("Resolve");
  await result("Resolved.");
  fireEvent.click(within(toasted()).getByRole("button", { name: "Undo" }));
  await result("Reopened.");
  expect(fetched.to("POST /api/issues/42/reopen")).toHaveLength(1);
});

test("a resolved issue can be reopened from its page", async () => {
  const fetched = open(
    [{ body: detail({ status: "resolved" }) }, { body: detail() }],
    {
      "POST /api/issues/42/reopen": {
        body: { ...row({ status: "open" }), changed: true },
      },
    },
  );
  await screen.findByRole("heading", { level: 1 });
  expect(screen.queryByRole("button", { name: "Resolve" })).toBeNull();
  press("Reopen");
  await result("Reopened.");
  expect(fetched.to("POST /api/issues/42/reopen")).toHaveLength(1);
});

test("a result is said only to a screen reader, the toast being what shows", async () => {
  open([{ body: detail() }, { body: detail({ status: "resolved" }) }], {
    "POST /api/issues/42/resolve": { body: row({ status: "resolved" }) },
  });
  await screen.findByRole("heading", { level: 1 });
  const region = screen.getByRole("status");
  expect(region).toHaveClass("result", "sr");
  press("Resolve");
  await result("Resolved.");
  expect(region).toHaveClass("result", "sr");
  expect(region).not.toHaveClass("notice");
  expect(toasted()).toHaveTextContent("Resolved.");
});

test("a refusal stays on the page, not hidden", async () => {
  open(detail(), {
    "POST /api/issues/42/resolve": {
      status: 404,
      body: { detail: "No such issue." },
    },
  });
  await screen.findByRole("heading", { level: 1 });
  press("Resolve");
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("No such issue.");
  expect(alert).not.toHaveClass("sr");
  expect(alert.closest(".sr")).toBeNull();
});

test("a mute's toast offers Undo, which unmutes", async () => {
  const until = Date.now() + 1440 * MIN;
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
  await screen.findByRole("heading", { level: 1 });
  press("Mute…");
  press("1 day");
  await result(`Muted until ${clock(until)}.`);
  expect(toasted()).toHaveTextContent(`Muted until ${clock(until)}.`);
  const undo = within(toasted()).getByRole("button", { name: "Undo" });
  expect(fetched.to("POST /api/issues/42/unmute")).toHaveLength(0);
  fireEvent.click(undo);
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/42/unmute")).toHaveLength(1);
  });
  await result("Unmuted.");
  expect(
    await screen.findByRole("button", { name: "Mute…" }),
  ).toBeInTheDocument();
});

test("after Undo the focus rests on Mute, where the state now shows", async () => {
  const until = Date.now() + 1440 * MIN;
  open(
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
  await screen.findByRole("heading", { level: 1 });
  press("Mute…");
  press("1 day");
  await result(`Muted until ${clock(until)}.`);
  // The mute's own focus has settled before the owner reaches for Undo.
  await waitFor(() => {
    expect(screen.getByRole("button", { name: "Unmute" })).toHaveFocus();
  });
  const undo = within(toasted()).getByRole("button", { name: "Undo" });
  undo.focus();
  fireEvent.click(undo);
  expect(document.body).toHaveFocus();
  await result("Unmuted.");
  await waitFor(() => {
    expect(screen.getByRole("button", { name: "Mute…" })).toHaveFocus();
  });
});

test("the copy button is a 44 px target on a coarse pointer", () => {
  // Its 28 px must not out-rank the coarse rule, so it is set for a fine
  // pointer only.
  const plain = css.replace(/@media[^{]*\{(?:[^{}]*\{[^}]*\})*[^}]*\}/g, "");
  expect(plain).not.toMatch(/\.issue-page \.code-h \.btn \{[^}]*min-height/);
  expect(css).toMatch(
    /@media \(pointer: fine\) \{\s*\.issue-page \.code-h \.btn \{[^}]*min-height: 28px;/,
  );
});

test("unmuting raises a toast and offers no Undo", async () => {
  open(
    [
      { body: detail({ muted: true, muted_until_ms: null }) },
      { body: detail() },
    ],
    { "POST /api/issues/42/unmute": { body: row() } },
  );
  await screen.findByRole("heading", { level: 1 });
  press("Unmute");
  await result("Unmuted.");
  expect(toasted()).toHaveTextContent("Unmuted.");
  expect(within(toasted()).queryByRole("button")).toBeNull();
});

test("ignoring raises a toast with its sentence and no Undo", async () => {
  open([{ body: detail() }, { body: detail({ status: "resolved" }) }], {
    "POST /api/issues/42/ignore": { body: row({ status: "resolved" }) },
  });
  await screen.findByRole("heading", { level: 1 });
  press("Ignore this pattern…");
  press("Ignore the pattern");
  const said =
    "This pattern is ignored on app from now on, and the issue is resolved.";
  await result(said);
  expect(toasted()).toHaveTextContent(said);
  expect(within(toasted()).queryByRole("button")).toBeNull();
});

test("a pin raises a toast too", async () => {
  open([{ body: detail() }, { body: detail({ pin: "alert" }) }], {
    "POST /api/issues/42/pin": { body: row({ pin: "alert" }) },
  });
  await screen.findByRole("heading", { level: 1 });
  fireEvent.change(screen.getByLabelText("Severity for this issue"), {
    target: { value: "alert" },
  });
  await result("Pinned to Always alert.");
  expect(toasted()).toHaveTextContent("Pinned to Always alert.");
});

test("a refused action raises no toast", async () => {
  open(detail(), {
    "POST /api/issues/42/resolve": {
      status: 404,
      body: { detail: "No such issue." },
    },
  });
  await screen.findByRole("heading", { level: 1 });
  press("Resolve");
  await screen.findByRole("alert");
  expect(document.querySelector(".toaster .toast")).toBeNull();
});

test("the assessment ends in its byline", async () => {
  open(assessed({ note: "The reply was cut short." }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  const byline = panel.querySelector(".byline");
  expect(byline).not.toBeNull();
  expect(panel.lastElementChild).toBe(byline);
  expect(
    [...(byline?.querySelectorAll("p") ?? [])].map((line) => line.textContent),
  ).toEqual([
    `Assessed by claude-haiku-5-5 ${clock(VERDICT.at_ms)}.`,
    "The reply was cut short.",
  ]);
  // It is no longer the heading's aside.
  expect(panel.querySelector("header")).not.toHaveTextContent("Assessed by");
});

test("an issue with no byline to give has none", async () => {
  open(assessed({ by: null, note: null }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(panel.querySelector(".byline")).toBeNull();
});

test("the history is a timeline on the left, beside the assessment", async () => {
  open(detail());
  await screen.findByRole("heading", { level: 1 });
  const main = document.querySelector(".issue-main");
  const side = document.querySelector(".issue-side");
  const history = screen.getByRole("region", { name: "History" });
  expect(main).toContainElement(history);
  expect(side).not.toContainElement(history);
  expect(side).toContainElement(
    screen.getByRole("region", { name: "Details" }),
  );
  expect(
    [...(main?.querySelectorAll("section > header h2") ?? [])].map(
      (h) => h.textContent,
    ),
  ).toEqual(["Assessment", "Occurrences", "History", "Samples"]);
  const [worse, first] = within(history).getAllByRole("listitem");
  for (const item of [worse, first]) {
    expect(item?.querySelector("time")).not.toBeNull();
    expect(item?.querySelector(".mark")).not.toBeNull();
    expect(item?.querySelector(".said")).not.toBeNull();
  }
  expect(said(history)).toEqual(["Got worse", "First seen"]);
});

function lines(): { no: string; text: string }[] {
  return [...document.querySelectorAll(".code .ln")].map((ln) => ({
    no: ln.querySelector(".no")?.textContent ?? "",
    text: ln.querySelector(".txt")?.textContent ?? "",
  }));
}

test("the samples are numbered lines in one code block", async () => {
  open(detail());
  const samples = await screen.findByRole("region", { name: "Samples" });
  expect(samples.querySelectorAll(".code")).toHaveLength(1);
  expect(lines()).toEqual([
    { no: "1", text: "error: publish to 'hallway' failed" },
    { no: "2", text: "info: publish to the bridge, token [redacted] sent" },
    { no: "3", text: "info: retrying" },
  ]);
  for (const no of document.querySelectorAll(".code .no")) {
    expect(no).toHaveAttribute("aria-hidden", "true");
  }
});

test("a sample of several lines is numbered line by line, on through the next", async () => {
  open(
    detail({
      samples: [
        { at_ms: NEWEST, slot: "first", text: "boom\n  at one\n  at two\n" },
        { at_ms: NEWEST + 1_000, slot: "recent", text: "again" },
      ],
    }),
  );
  await screen.findByRole("region", { name: "Samples" });
  expect(lines()).toEqual([
    { no: "1", text: "boom" },
    { no: "2", text: "  at one" },
    { no: "3", text: "  at two" },
    { no: "4", text: "again" },
  ]);
});

function clipboard(write: (text: string) => Promise<void>) {
  vi.stubGlobal("navigator", { clipboard: { writeText: write } });
}

test("Copy puts the sample text on the clipboard without its numbers and says how many lines", async () => {
  const write = vi.fn(() => Promise.resolve());
  clipboard(write);
  open(detail());
  const samples = await screen.findByRole("region", { name: "Samples" });
  fireEvent.click(within(samples).getByRole("button", { name: "Copy" }));
  await waitFor(() => {
    expect(toasted()).toHaveTextContent("Copied 3 sample lines");
  });
  expect(write).toHaveBeenCalledWith(
    [
      "error: publish to 'hallway' failed",
      "info: publish to the bridge, token [redacted] sent",
      "info: retrying",
    ].join("\n"),
  );
  // No second live region of its own: the toast announces it.
  expect(screen.getAllByRole("status")).toHaveLength(1);
  expect(toasted().querySelector("[aria-hidden]")).toBeNull();
});

test("one copied line is not plural", async () => {
  clipboard(() => Promise.resolve());
  open(
    detail({ samples: [{ at_ms: NEWEST, slot: "first", text: "only one" }] }),
  );
  const samples = await screen.findByRole("region", { name: "Samples" });
  fireEvent.click(within(samples).getByRole("button", { name: "Copy" }));
  await waitFor(() => {
    expect(toasted()).toHaveTextContent("Copied 1 sample line");
  });
  expect(toasted()).not.toHaveTextContent("lines");
});

test("a page that cannot copy says so in a toast", async () => {
  clipboard(() => Promise.reject(new Error("denied")));
  open(detail());
  const samples = await screen.findByRole("region", { name: "Samples" });
  fireEvent.click(within(samples).getByRole("button", { name: "Copy" }));
  await waitFor(() => {
    expect(toasted()).toHaveTextContent(
      "This page cannot copy. Select the text and copy it yourself.",
    );
  });
});

test("no samples, no copy button", async () => {
  open(detail({ samples: [] }));
  const samples = await screen.findByRole("region", { name: "Samples" });
  expect(within(samples).queryByRole("button", { name: "Copy" })).toBeNull();
  expect(samples.querySelector(".code")).toBeNull();
});

test("the code block, the grid and the pill are set as the design has them", () => {
  const block = (selector: string) => {
    const start = css.indexOf(`\n${selector} {`);
    return start < 0 ? "" : css.slice(start, css.indexOf("}", start));
  };
  const code = block(".issue-page .code");
  expect(code).toContain("background: var(--sunk);");
  expect(code).toContain("border-radius: var(--r-control);");
  expect(code).toContain("font-family: var(--mono);");
  expect(code).toContain("font-size: 13px;");
  // Long lines scroll inside the block, never the page.
  expect(block(".issue-page .code-body")).toContain("overflow-x: auto;");
  expect(block(".issue-page .code .ln")).toContain(
    "grid-template-columns: 36px auto;",
  );
  expect(block(".issue-page .code .no")).toContain("user-select: none;");
  expect(css).toMatch(
    /\.issue-cols \{[^}]*grid-template-columns: minmax\(0, 1fr\) 300px;/,
  );
  expect(block(".pill")).toContain("background: var(--amber-wash);");
  expect(block(".pill")).toContain("color: var(--amber-ink);");
  expect(block(".pill.done")).toContain("background: var(--sunk);");
  expect(block(".pill.down")).toContain("color: var(--red);");
});

test("a forced palette keeps the pill, the timeline and the numbers readable", () => {
  const start = css.indexOf("@media (forced-colors: active)");
  const forced = css.slice(start, css.indexOf("\n}\n", start));
  expect(forced).toMatch(/\.pill i[^{]*\{[^}]*forced-color-adjust: none;/);
  expect(forced).toMatch(
    /\.issue-page \.history li::after[^{]*\{[^}]*background: GrayText;/,
  );
  // The pill's edge is drawn in a transparent border, which a forced palette
  // turns into a line.
  expect(css).toMatch(/\n\.pill \{[^}]*border: 1px solid transparent;/);
});

test("the chips in the page's heading are set on the scale, not at body size", () => {
  const plain = css.replace(/\s+/g, " ");
  expect(plain).toMatch(
    /\.page-head h1 \.tok \{[^}]*font-size: var\(--t-20\);/,
  );
});

test("an unassessed issue of a learning source says why and what comes next", async () => {
  const until = Date.now() + 2 * 24 * H;
  open(detail({ source_learning_until_ms: until }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(panel).toHaveTextContent(
    `Not assessed yet. nas is still learning until ${clock(until)}: what its logs show is recorded but not sent to the model until then. Once learning ends this is assessed, and it alerts only if it gets worse or comes back.`,
  );
  expect(
    within(panel).getByRole("link", { name: "What learning does" }),
  ).toHaveAttribute("href", "/tuning/learning");
  expect(
    within(panel).queryByRole("link", { name: "Model providers" }),
  ).toBeNull();
});

test("an unassessed issue of a source that finished learning keeps the Model providers sentence", async () => {
  open(detail({ source_learning_until_ms: Date.now() - H }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(panel).toHaveTextContent(
    "Not assessed yet. It is assessed when a run uses the model. See Model providers.",
  );
  expect(within(panel).queryByText(/still learning/)).toBeNull();
});

const MODEL_ON = {
  state: "on",
  reason: null,
  sentence: null,
  preset: "anthropic",
  model: "claude-haiku-5-5",
  priced: true,
  last_error: null,
};

test("Assess now asks the hub and shows the assessment it returns", async () => {
  const fetched = open(detail({ model: MODEL_ON }), {
    "POST /api/issues/42/assess": {
      body: assessed(
        { action: "mute_day", action_reason: "A nightly retry." },
        { model: MODEL_ON },
      ),
    },
  });
  const panel = await screen.findByRole("region", { name: "Assessment" });
  fireEvent.click(within(panel).getByRole("button", { name: "Assess now" }));
  expect(
    await within(panel).findByText("Suggested: Mute for a day"),
  ).toBeInTheDocument();
  expect(panel).toHaveTextContent("A nightly retry.");
  expect(fetched.to("POST /api/issues/42/assess")).toHaveLength(1);
  // Nothing is applied.
  expect(fetched.to("POST /api/issues/42/mute")).toHaveLength(0);
  expect(screen.getByRole("button", { name: "Mute…" })).toHaveClass("primary");
});

test("while it is out the button says so", async () => {
  open(detail({ model: MODEL_ON }), {
    "POST /api/issues/42/assess": { hang: true },
  });
  const panel = await screen.findByRole("region", { name: "Assessment" });
  fireEvent.click(within(panel).getByRole("button", { name: "Assess now" }));
  expect(
    await within(panel).findByRole("button", { name: "Assessing…" }),
  ).toBeInTheDocument();
});

test("an assessed issue offers Assess again", async () => {
  open(assessed({}, { model: MODEL_ON }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(
    within(panel).getByRole("button", { name: "Assess again" }),
  ).toBeInTheDocument();
});

test("without the model the button is disabled and says why", async () => {
  open(
    detail({
      model: {
        ...MODEL_ON,
        state: "off",
        reason: "no_provider",
        sentence:
          "No model provider is set up, so Panoptes runs without the model.",
      },
    }),
  );
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(
    within(panel).getByRole("button", { name: "Assess now" }),
  ).toHaveAttribute("aria-disabled", "true");
  expect(panel).toHaveTextContent(
    "No model provider is set up, so Panoptes runs without the model.",
  );
});

test("a refusal shows the hub's sentence and keeps the panel", async () => {
  open(detail({ model: MODEL_ON }), {
    "POST /api/issues/42/assess": {
      status: 422,
      body: {
        detail: "The monthly spending cap was reached, so nothing was sent.",
      },
    },
  });
  const panel = await screen.findByRole("region", { name: "Assessment" });
  fireEvent.click(within(panel).getByRole("button", { name: "Assess now" }));
  expect(
    await within(panel).findByText(
      "The monthly spending cap was reached, so nothing was sent.",
    ),
  ).toBeInTheDocument();
  expect(
    within(panel).getByRole("button", { name: "Assess now" }),
  ).toBeInTheDocument();
});

test("each action is said in the page's own words", async () => {
  const words: [string, string][] = [
    ["mute_hour", "Mute for an hour"],
    ["mute_day", "Mute for a day"],
    ["mute_week", "Mute for a week"],
    ["ignore_pattern", "Ignore this pattern…"],
    ["pin_ignore", "Set to Noise"],
    ["pin_digest", "Set to Digest only"],
    ["pin_alert", "Set to Always alert"],
    ["resolve", "Resolve"],
    ["fix", "Copy details for your agent"],
  ];
  for (const [action, said] of words) {
    cleanup();
    open(assessed({ action, action_reason: "Why." }, { model: MODEL_ON }));
    const panel = await screen.findByRole("region", { name: "Assessment" });
    expect(within(panel).getByText(`Suggested: ${said}`)).toBeInTheDocument();
  }
  for (const action of ["none", null]) {
    cleanup();
    open(assessed({ action, action_reason: "" }, { model: MODEL_ON }));
    const panel = await screen.findByRole("region", { name: "Assessment" });
    expect(within(panel).queryByText(/^Suggested:/)).toBeNull();
  }
});

test("a fix offers the details for your agent", async () => {
  const writeText = vi.fn(() => Promise.resolve());
  Object.assign(navigator, { clipboard: { writeText } });
  open(
    assessed(
      { action: "fix", action_reason: "It will not recover." },
      { model: MODEL_ON, agent_details: "Panoptes found the problem below." },
    ),
  );
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(panel).toHaveTextContent(
    "Holds this issue's host and container names and sample log lines. It leaves Panoptes only when you paste it somewhere.",
  );
  expect(
    within(panel).getByRole("textbox", { name: "Details for your agent" }),
  ).toHaveValue("Panoptes found the problem below.");
  fireEvent.click(
    within(panel).getByRole("button", { name: "Copy details for your agent" }),
  );
  await waitFor(() => {
    expect(writeText).toHaveBeenCalledWith("Panoptes found the problem below.");
  });
});

test("no agent details, no copy button", async () => {
  open(
    assessed(
      { action: "fix", action_reason: "Why." },
      { model: MODEL_ON, agent_details: null },
    ),
  );
  const panel = await screen.findByRole("region", { name: "Assessment" });
  expect(
    within(panel).queryByRole("button", {
      name: "Copy details for your agent",
    }),
  ).toBeNull();
});

test("under a dry run the button says Assess now sends nothing", async () => {
  open(
    detail({
      model: {
        ...MODEL_ON,
        state: "dry_run",
        reason: "dry_run",
        sentence:
          "Dry run is on: requests are written to the hub's log instead of being sent.",
      },
    }),
  );
  const panel = await screen.findByRole("region", { name: "Assessment" });
  const button = within(panel).getByRole("button", { name: "Assess now" });
  expect(button).toHaveAttribute("aria-disabled", "true");
  expect(panel).toHaveTextContent(
    "Dry run is on, so Assess now sends nothing to the model.",
  );
  expect(panel).not.toHaveTextContent("written to the hub's log");
  expect(within(panel).getByRole("link", { name: "Dry run" })).toHaveAttribute(
    "href",
    "/settings/dry-run",
  );
});

test("Assess now sits in its own block, not the assessment's prose styles", async () => {
  // `.issue-page .assess` pads the assessment's prose with no bottom edge,
  // which left the button flush with the panel's foot.
  open(detail({ model: MODEL_ON }));
  const panel = await screen.findByRole("region", { name: "Assessment" });
  const button = within(panel).getByRole("button", { name: "Assess now" });
  expect(button.closest(".assess-now")).not.toBeNull();
  expect(button.closest(".assess")).toBeNull();
});

test("opened from the list, Issues goes back to the list as it was", async () => {
  open(detail(), {}, "/issues/42", { from: "/issues?kind=log&group=host" });
  const crumbs = await screen.findByRole("navigation", { name: "Breadcrumb" });
  const back = within(crumbs).getByRole("link", { name: "Issues" });
  expect(back).toHaveAttribute("href", "/issues?kind=log&group=host");
  const spy = vi.spyOn(window.history, "back").mockImplementation(() => {});
  fireEvent.click(back);
  expect(spy).toHaveBeenCalledTimes(1);
  spy.mockRestore();
});

test("opened from anywhere else, Issues opens the list afresh", async () => {
  open(detail());
  const crumbs = await screen.findByRole("navigation", { name: "Breadcrumb" });
  const spy = vi.spyOn(window.history, "back");
  fireEvent.click(within(crumbs).getByRole("link", { name: "Issues" }));
  expect(spy).not.toHaveBeenCalled();
  expect(window.location.pathname).toBe("/issues");
  spy.mockRestore();
});

test("a modified click on Issues opens the list as any link would", async () => {
  open(detail(), {}, "/issues/42", { from: "/issues?kind=log" });
  const crumbs = await screen.findByRole("navigation", { name: "Breadcrumb" });
  const spy = vi.spyOn(window.history, "back").mockImplementation(() => {});
  fireEvent.click(within(crumbs).getByRole("link", { name: "Issues" }), {
    metaKey: true,
  });
  expect(spy).not.toHaveBeenCalled();
  spy.mockRestore();
});

// --- related issues ----------------------------------------------------------------------

const RELATED = [
  row({
    id: 43,
    title: "Connection lost to the Apple TV",
    topic: "Apple TV connection",
  }),
  row({
    id: 44,
    title: "Response without a request",
    topic: "Apple TV connection",
    status: "open",
  }),
];

test("an issue with a topic shows it and lists its related issues", async () => {
  open(
    detail({
      topic: "Apple TV connection",
      related: 2,
      related_issues: RELATED,
    }),
  );
  const panel = await screen.findByRole("region", { name: "Related issues" });
  expect(panel).toHaveTextContent("Apple TV connection");
  expect(
    within(panel)
      .getAllByRole("link")
      .map((a) => a.getAttribute("href")),
  ).toEqual(["/issues/43", "/issues/44"]);
  // Labelled, since a model wrote it: never mistaken for one of Panoptes's own tags.
  expect(line()).toHaveTextContent("Topic: Apple TV connection");
});

test("the related panel names each issue's host", async () => {
  open(
    detail({
      topic: "Apple TV connection",
      related: 2,
      related_issues: [
        row({ id: 43, topic: "Apple TV connection" }),
        row({
          id: 44,
          topic: "Apple TV connection",
          source: { id: 2, name: "Kitchen hub" },
          stream: null,
        }),
      ],
    }),
  );
  const panel = await screen.findByRole("region", { name: "Related issues" });
  const items = within(panel).getAllByRole("listitem");
  expect(items[0]).toHaveTextContent("nas");
  expect(items[1]).toHaveTextContent("Kitchen hub");
});

test("an issue with no related issues has no panel for them", async () => {
  open(detail({ topic: "Disk filling up", related: 0, related_issues: [] }));
  await screen.findByRole("heading", { level: 1 });
  expect(screen.queryByRole("region", { name: "Related issues" })).toBeNull();
});

test("resolving an issue offers to resolve its related ones, and does only when asked", async () => {
  const before = detail({
    topic: "Apple TV connection",
    related: 2,
    related_issues: RELATED,
  });
  const after = { ...before, status: "resolved" };
  const fetched = open([{ body: before }, { body: after }, { body: after }], {
    "POST /api/issues/42/resolve": { body: { ...row(), status: "resolved" } },
    "POST /api/issues/43/resolve": {
      body: { ...RELATED[0], status: "resolved" },
    },
    "POST /api/issues/44/resolve": {
      body: { ...RELATED[1], status: "resolved" },
    },
  });
  fireEvent.click(await screen.findByRole("button", { name: "Resolve" }));
  const offer = await screen.findByRole("group", {
    name: "Related issues still open",
  });
  expect(offer).toHaveTextContent("2 related issues are still open.");
  expect(fetched.to("POST /api/issues/43/resolve")).toHaveLength(0);
  expect(
    within(offer).getByRole("link", { name: "Show them" }),
  ).toHaveAttribute("href", "/issues?topic=Apple+TV+connection&group=none");
  fireEvent.click(
    within(offer).getByRole("button", { name: "Resolve them too" }),
  );
  await result("Resolved 2.");
  expect(
    fetched.calls.filter((c) => c.method === "POST").map((c) => c.path),
  ).toEqual([
    "/api/issues/42/resolve",
    "/api/issues/43/resolve",
    "/api/issues/44/resolve",
  ]);
});

test("the related panel names each issue by its summary and lists five, linking to the rest", async () => {
  const many = Array.from({ length: 7 }, (_, n) =>
    row({
      id: 50 + n,
      title: `ERR Service Unavailable id=${String(n)}`,
      summary: n === 0 ? null : `The tunnel was down, time ${String(n)}.`,
      topic: "Remote agent tunnel unavailable",
    }),
  );
  open(
    detail({
      topic: "Remote agent tunnel unavailable",
      related: 7,
      related_issues: many,
    }),
  );
  const panel = await screen.findByRole("region", { name: "Related issues" });
  const links = within(panel).getAllByRole("link");
  expect(links.map((a) => a.textContent)).toEqual([
    "ERR Service Unavailable id=0",
    "The tunnel was down, time 1.",
    "The tunnel was down, time 2.",
    "The tunnel was down, time 3.",
    "The tunnel was down, time 4.",
    "Show all 7",
  ]);
  expect(links[5]).toHaveAttribute(
    "href",
    "/issues?topic=Remote+agent+tunnel+unavailable&group=none",
  );
});

test("the history shows the reason given, as text", async () => {
  open(
    detail({
      events: [
        {
          at_ms: Date.now() - 5 * MIN,
          type: "resolved",
          detail: { by: "owner", reason: "<b>Fixed</b> the cable." },
        },
      ],
    }),
  );
  await screen.findByRole("heading", { level: 1 });
  const history = screen.getByRole("region", { name: "History" });
  expect(history.querySelector(".why")).toHaveTextContent(
    "<b>Fixed</b> the cable.",
  );
  expect(history.querySelector(".why b")).toBeNull();
});

test("a mute from the issue page can carry a reason", async () => {
  const fetched = open(
    [{ body: detail() }, { body: detail({ muted: true }) }],
    {
      "POST /api/issues/42/mute": { body: row({ muted: true }) },
    },
  );
  await screen.findByRole("heading", { level: 1 });
  press("Mute…");
  fireEvent.input(screen.getByLabelText("Reason (optional)"), {
    target: { value: "Planned work" },
  });
  press("1 hour");
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/42/mute")[0]?.body).toEqual({
      for_minutes: 60,
      reason: "Planned work",
    });
  });
});

test("a reason for marking resolved can be added from its toast", async () => {
  const fetched = open(
    [{ body: detail() }, { body: detail({ status: "resolved" }) }],
    {
      "POST /api/issues/42/resolve": { body: row({ status: "resolved" }) },
      "POST /api/issues/42/reason": { body: row({ status: "resolved" }) },
    },
  );
  await screen.findByRole("heading", { level: 1 });
  press("Resolve");
  fireEvent.click(await screen.findByRole("button", { name: "Add a reason" }));
  fireEvent.input(screen.getByRole("textbox", { name: "Reason" }), {
    target: { value: "Fixed the cable." },
  });
  press("Keep reason");
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/42/reason")[0]?.body).toEqual({
      reason: "Fixed the cable.",
    });
  });
});
