import { fireEvent, screen, waitFor, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import {
  deletedClassesIn,
  pickerSources,
  press,
  selectsOutOfSystem,
  type Reply,
  winning,
} from "../test-helpers";
import { HOUR, openAt, summary, toast } from "./test-kit";

type Body = Record<string, unknown>;

function stream(overrides: Body = {}): Body {
  return {
    id: 11,
    name: "app",
    pin: "digest",
    origin: "owner",
    source: { id: 1, name: "nas" },
    ...overrides,
  };
}

function issue(overrides: Body = {}): Body {
  return {
    id: 42,
    title: "ERROR slow query after <n> ms",
    pin: "alert",
    status: "open",
    last_seen_ms: Date.now() - 2 * HOUR,
    source: { id: 1, name: "nas" },
    stream: { id: 12, name: "db" },
    ...overrides,
  };
}

function pins(overrides: Body = {}): Reply {
  const issues = (overrides.issues as Body[] | undefined) ?? [issue()];
  return {
    body: {
      streams: [
        stream(),
        stream({
          id: 21,
          name: "mqtt",
          pin: "ignore",
          origin: "suggestion",
          source: { id: 2, name: "edge-1" },
        }),
      ],
      issues,
      issues_total: issues.length,
      ...overrides,
    },
  };
}

function open(routes: Parameters<typeof openAt>[1]) {
  return openAt("/tuning/severity", {
    "GET /api/sources/streams": pickerSources(),
    ...routes,
  });
}

async function panel(): Promise<HTMLElement> {
  const found = await screen.findByRole("region", { name: "Severity" });
  await waitFor(() => {
    expect(found).not.toHaveTextContent("Reading the pins.");
  });
  return found;
}

function table(name: string): HTMLElement {
  return screen.getByRole("table", { name });
}

test("lists the pinned streams with who set each pin, and the issues with a pin of their own", async () => {
  open({
    "GET /api/tuning": summary({ severity: 3 }),
    "GET /api/tuning/severity": pins(),
  });
  await panel();
  expect(
    screen.getByRole("heading", { level: 3, name: "Streams" }),
  ).toBeVisible();
  const [app, mqtt] = within(table("Pinned streams"))
    .getAllByRole("row")
    .slice(1) as [HTMLElement, HTMLElement];
  expect(within(app).getByRole("link", { name: "app on nas" })).toHaveAttribute(
    "href",
    "/hosts/1",
  );
  expect(
    within(app).getByRole("combobox", { name: "Issues of app on nas" }),
  ).toHaveValue("digest");
  expect(app).toHaveTextContent("You");
  expect(
    within(mqtt).getByRole("combobox", {
      name: "Issues of mqtt on edge-1",
    }),
  ).toHaveValue("ignore");
  expect(mqtt).toHaveTextContent("A suggestion you accepted");
  expect(
    within(within(app).getByRole("combobox", { name: "Issues of app on nas" }))
      .getAllByRole("option")
      .map((o) => o.textContent),
  ).toEqual(["Always alert", "Digest only", "Noise", "As assessed"]);

  expect(
    screen.getByRole("heading", {
      level: 3,
      name: "Issues with a pin of their own",
    }),
  ).toBeVisible();
  const [row] = within(table("Pinned issues")).getAllByRole("row").slice(1) as [
    HTMLElement,
  ];
  const link = within(row).getByRole("link", {
    name: "ERROR slow query after n ms",
  });
  expect(link).toHaveAttribute("href", "/issues/42");
  expect(link.querySelector(".tok")).toHaveTextContent("n");
  expect(row).toHaveTextContent("db on nas");
  expect(
    within(row).getByRole("combobox", {
      name: "Severity of ERROR slow query after <n> ms",
    }),
  ).toHaveValue("alert");
  expect(row).toHaveTextContent("Open");
  expect(row).toHaveTextContent("2 h ago");
  const tabs = screen.getByRole("navigation", { name: "Tuning" });
  expect(
    await within(tabs).findByRole("link", { name: /^Severity\s*3$/ }),
  ).toHaveAttribute("aria-current", "page");
  expect(deletedClassesIn()).toEqual([]);
  expect(selectsOutOfSystem()).toEqual([]);
});

test("changing a stream's pin posts it, says so and makes the pin the owner's", async () => {
  const fetched = open({
    "GET /api/tuning/severity": pins(),
    "POST /api/streams/21/pin": { body: { id: 21, pin: "digest" } },
  });
  await panel();
  const select = screen.getByRole("combobox", {
    name: "Issues of mqtt on edge-1",
  });
  fireEvent.change(select, { target: { value: "digest" } });
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Pinned to Digest only.");
  });
  expect(fetched.to("POST /api/streams/21/pin")[0]?.body).toEqual({
    pin: "digest",
  });
  const row = select.closest("tr") as HTMLElement;
  expect(row).toHaveTextContent("You");
  expect(row).not.toHaveTextContent("A suggestion you accepted");
  // The page counts its tabs again.
  await waitFor(() => {
    expect(fetched.to("GET /api/tuning").length).toBeGreaterThan(1);
  });
});

test("As assessed takes a stream's pin away, and Undo puts it back", async () => {
  const fetched = open({
    "GET /api/tuning/severity": [pins(), pins()],
    "POST /api/streams/11/pin": { body: { id: 11, pin: null } },
  });
  await panel();
  fireEvent.change(
    screen.getByRole("combobox", { name: "Issues of app on nas" }),
    { target: { value: "" } },
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Pin removed.");
  });
  expect(fetched.to("POST /api/streams/11/pin")[0]?.body).toEqual({
    pin: null,
  });
  expect(screen.queryByRole("link", { name: "app on nas" })).toBeNull();

  fireEvent.click(within(toast()).getByRole("button", { name: "Undo" }));
  await waitFor(() => {
    expect(fetched.to("POST /api/streams/11/pin")).toHaveLength(2);
  });
  expect(fetched.to("POST /api/streams/11/pin")[1]?.body).toEqual({
    pin: "digest",
  });
  expect(await screen.findByRole("link", { name: "app on nas" })).toBeVisible();
});

test("an issue's own pin is changed and removed here too", async () => {
  const fetched = open({
    "GET /api/tuning/severity": pins(),
    "POST /api/issues/42/pin": { body: { id: 42 } },
  });
  await panel();
  const select = screen.getByRole("combobox", {
    name: "Severity of ERROR slow query after <n> ms",
  });
  fireEvent.change(select, { target: { value: "ignore" } });
  expect(fetched.to("POST /api/issues/42/pin")).toHaveLength(0);
  expect(
    screen.getByRole("group", { name: "Pin this issue to Noise?" }),
  ).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Pin it" }));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Pinned to Noise.");
  });
  expect(fetched.to("POST /api/issues/42/pin")[0]?.body).toEqual({
    pin: "ignore",
  });
  fireEvent.change(select, { target: { value: "" } });
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Pin removed.");
  });
  expect(fetched.to("POST /api/issues/42/pin")[1]?.body).toEqual({ pin: null });
  expect(
    screen.queryByRole("heading", { name: "Issues with a pin of their own" }),
  ).toBeNull();
});

test("the question before a quieter pin stands inside the panel, and is set as a question", async () => {
  open({ "GET /api/tuning/severity": pins() });
  await panel();
  fireEvent.change(
    screen.getByRole("combobox", { name: "Issues of app on nas" }),
    { target: { value: "ignore" } },
  );
  const question = await screen.findByRole("group", {
    name: "Pin everything on app on nas to Noise?",
  });
  expect(question.parentElement).toHaveClass("tu-panel");
  // Its own full width and the panel's margins would add up to more than the
  // panel is wide.
  expect(winning(question, "margin-left")).toBe("12px");
  expect(winning(question, "margin-right")).toBe("12px");
  expect(winning(question, "width")).toBe("auto");
  const heading = within(question).getByRole("heading", { level: 3 });
  expect(winning(heading, "color")).toBe("var(--ink)");
  expect(winning(heading, "font-size")).toBe("15px");
  expect(winning(heading, "font-weight")).toBe("600");
});

test("a choice made while another change is on its way is put back, and the select keeps the focus", async () => {
  let answer: (() => void) | undefined;
  const fetched = open({
    "GET /api/tuning/severity": pins(),
    "POST /api/streams/11/pin": {
      after: new Promise<void>((resolve) => {
        answer = resolve;
      }),
      body: { id: 11, pin: "alert" },
    },
  });
  await panel();
  const first = screen.getByRole("combobox", {
    name: "Issues of app on nas",
  });
  first.focus();
  fireEvent.change(first, { target: { value: "alert" } });
  await waitFor(() => {
    expect(fetched.to("POST /api/streams/11/pin")).toHaveLength(1);
  });
  expect(first).toBeEnabled();
  expect(first).toHaveFocus();
  const other = screen.getByRole("combobox", {
    name: "Issues of mqtt on edge-1",
  });
  fireEvent.change(other, { target: { value: "alert" } });
  expect(other).toHaveValue("ignore");
  expect(fetched.to("POST /api/streams/21/pin")).toHaveLength(0);
  answer?.();
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Pinned to Always alert.");
  });
  expect(first).toHaveValue("alert");
});

test("a refused change shows the hub's sentence and reads the pins again", async () => {
  const fetched = open({
    "GET /api/tuning/severity": [pins(), pins({ streams: [] })],
    "POST /api/streams/11/pin": {
      status: 404,
      body: { detail: "No such stream." },
    },
  });
  await panel();
  fireEvent.change(
    screen.getByRole("combobox", { name: "Issues of app on nas" }),
    { target: { value: "alert" } },
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("No such stream.");
  await waitFor(() => {
    expect(fetched.to("GET /api/tuning/severity")).toHaveLength(2);
  });
  await waitFor(() => {
    expect(screen.queryByRole("link", { name: "app on nas" })).toBeNull();
  });
});

test("says how many more issues are pinned than it lists", async () => {
  open({
    "GET /api/tuning/severity": pins({ issues_total: 203 }),
  });
  const shown = await panel();
  expect(shown).toHaveTextContent(
    "and 202 more, seen longer ago; each shows its pin on its own page.",
  );
});

test("with nothing pinned it says so, and what a pin is", async () => {
  open({
    "GET /api/tuning/severity": pins({ streams: [], issues: [] }),
  });
  const shown = await panel();
  expect(within(shown).getByText("Nothing is pinned.")).toBeVisible();
  expect(shown).toHaveTextContent(
    "A pin sets how loud the issues of a stream, or one issue, are, whatever the model makes of them: always alert, digest only, or noise. One you set on a stream covers its container's problems too, such as a crash. One Panoptes suggested or is trying out covers log issues only.",
  );
  expect(within(shown).queryByRole("table")).toBeNull();
});

test("a stream is pinned here, from the streams still listed", async () => {
  const picker = pickerSources();
  const sources = (picker.body as { sources: Body[] }).sources;
  (sources[0] as { streams: Body[] }).streams.push({
    id: 13,
    name: "old",
    gone: true,
  });
  const fetched = open({
    "GET /api/sources/streams": picker,
    "GET /api/tuning/severity": [
      pins({ streams: [], issues: [] }),
      pins({
        streams: [stream({ id: 12, name: "db", pin: "alert" })],
        issues: [],
      }),
    ],
    "POST /api/streams/12/pin": { body: { id: 12, pin: "alert" } },
  });
  await panel();
  press("Pin a stream");
  const form = screen.getByRole("form", { name: "Pin a stream" });
  const which = within(form).getByLabelText("Stream");
  await within(which).findByRole("option", { name: "db" });
  expect(
    within(which)
      .getAllByRole("option")
      .map((o) => o.textContent),
  ).toEqual(["Choose a stream", "app", "db"]);

  // Nothing chosen is said here, without asking the hub.
  press("Pin the stream");
  expect(await within(form).findByRole("alert")).toHaveTextContent(
    "Choose the stream to pin.",
  );
  fireEvent.change(which, { target: { value: "12" } });
  fireEvent.change(within(form).getByLabelText("Its issues"), {
    target: { value: "alert" },
  });
  press("Pin the stream");
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Pinned to Always alert.");
  });
  expect(fetched.to("POST /api/streams/12/pin")[0]?.body).toEqual({
    pin: "alert",
  });
  expect(await screen.findByRole("link", { name: "db on nas" })).toBeVisible();
  expect(screen.queryByRole("form")).toBeNull();
  expect(screen.getByRole("button", { name: "Pin a stream" })).toHaveFocus();
});

test("pins that cannot be read say so and can be tried again", async () => {
  open({
    "GET /api/tuning/severity": [
      { status: 500, body: { detail: "The hub could not read the pins." } },
      pins(),
    ],
  });
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The hub could not read the pins.",
  );
  press("Try again");
  expect(await screen.findByRole("link", { name: "app on nas" })).toBeVisible();
});
