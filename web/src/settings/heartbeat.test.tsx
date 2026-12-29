import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { App } from "../app";
import { keep, kept } from "../kept";
import { clock } from "../format";
import { held, press, signedInRoutes, stubApi } from "../test-helpers";
import { inTurn } from "../unsaved";

const ADDRESS = "http://127.0.0.1:9/ping/test-heartbeat-not-real";
const PINGED = Date.UTC(2026, 10, 19, 9, 30, 0);

function stored(overrides: Record<string, unknown> = {}) {
  return {
    url_set: true,
    last_ms: null,
    ok: null,
    problem: null,
    failing_since_ms: null,
    ...overrides,
  };
}

type Routes = Parameters<typeof stubApi>[0];

async function openPage(routes: Routes) {
  const api = stubApi(signedInRoutes(routes));
  window.history.replaceState(null, "", "/settings/heartbeat");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Heartbeat" });
  return api;
}

test("saves the address and empties the field", async () => {
  const api = await openPage({
    "GET /api/settings/heartbeat": { body: stored({ url_set: false }) },
    "PUT /api/settings/heartbeat": { body: stored() },
  });
  const input = await screen.findByLabelText("Heartbeat address");
  fireEvent.input(input, { target: { value: ADDRESS } });
  press("Save");
  await screen.findByText("Address set");
  const put = api.to("PUT /api/settings/heartbeat");
  expect(put).toHaveLength(1);
  expect(put[0]?.body).toEqual({ url: ADDRESS });
  expect(document.body.textContent).not.toContain("test-heartbeat-not-real");
  expect(screen.queryByLabelText("Heartbeat address")).toBeNull();
  expect(document.querySelectorAll("input")).toHaveLength(0);
});

test("the field is empty as soon as the request goes, even when it is refused", async () => {
  await openPage({
    "GET /api/settings/heartbeat": { body: stored({ url_set: false }) },
    "PUT /api/settings/heartbeat": {
      status: 422,
      body: { detail: "The address must be an http or https address." },
    },
  });
  const input =
    await screen.findByLabelText<HTMLInputElement>("Heartbeat address");
  fireEvent.input(input, { target: { value: ADDRESS } });
  press("Save");
  expect(
    await screen.findByText("The address must be an http or https address."),
  ).toBeInTheDocument();
  expect(input.value).toBe("");
  expect(document.body.textContent).not.toContain("test-heartbeat-not-real");
});

test("Discard empties the field and sends nothing", async () => {
  const api = await openPage({
    "GET /api/settings/heartbeat": { body: stored({ url_set: false }) },
  });
  const input =
    await screen.findByLabelText<HTMLInputElement>("Heartbeat address");
  fireEvent.input(input, { target: { value: ADDRESS } });
  press("Discard");
  expect(input.value).toBe("");
  expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  expect(api.to("PUT /api/settings/heartbeat")).toHaveLength(0);
});

test("shows the refusal sentence", async () => {
  await openPage({
    "GET /api/settings/heartbeat": { body: stored({ url_set: false }) },
    "PUT /api/settings/heartbeat": {
      status: 422,
      body: { detail: "That is not an address Panoptes can ping." },
    },
  });
  fireEvent.input(await screen.findByLabelText("Heartbeat address"), {
    target: { value: "nonsense" },
  });
  press("Save");
  expect(
    await screen.findByText("That is not an address Panoptes can ping."),
  ).toBeInTheDocument();
});

test("removes the address after confirming", async () => {
  const api = await openPage({
    "GET /api/settings/heartbeat": { body: stored() },
    "DELETE /api/settings/heartbeat": { status: 204 },
  });
  await screen.findByText("Address set");
  press("Remove address");
  expect(api.to("DELETE /api/settings/heartbeat")).toHaveLength(0);
  fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
  await screen.findByLabelText("Heartbeat address");
  expect(api.to("DELETE /api/settings/heartbeat")).toHaveLength(1);
  expect(screen.queryByText("Address set")).toBeNull();
});

test("cancelling the removal sends nothing", async () => {
  const api = await openPage({
    "GET /api/settings/heartbeat": { body: stored() },
  });
  await screen.findByText("Address set");
  press("Remove address");
  fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
  expect(screen.getByText("Address set")).toBeInTheDocument();
  expect(api.to("DELETE /api/settings/heartbeat")).toHaveLength(0);
});

test("replacing the address sends the new one", async () => {
  const api = await openPage({
    "GET /api/settings/heartbeat": { body: stored() },
    "PUT /api/settings/heartbeat": { body: stored() },
  });
  await screen.findByText("Address set");
  press("Replace address");
  fireEvent.input(await screen.findByLabelText("Heartbeat address"), {
    target: { value: ADDRESS },
  });
  press("Save");
  await screen.findByText("Address set");
  expect(api.to("PUT /api/settings/heartbeat")[0]?.body).toEqual({
    url: ADDRESS,
  });
});

test("the test ping's live region is there before the test and filled after it", async () => {
  await openPage({
    "GET /api/settings/heartbeat": { body: stored() },
    "POST /api/settings/heartbeat/test": { body: { ok: true, problem: null } },
  });
  await screen.findByText("Address set");
  const region = document.querySelector<HTMLElement>(
    '.set-ping[role="status"]',
  );
  expect(region).not.toBeNull();
  expect(region?.getAttribute("role")).toBe("status");
  expect(region?.textContent).toBe("");
  press("Send a test ping");
  await waitFor(() => {
    expect(region?.textContent).toBe("Answered");
  });
  expect(document.querySelector('.set-ping[role="status"]')).toBe(region);
});

test("a test whose result cannot be read back says so and keeps the answer", async () => {
  await openPage({
    "GET /api/settings/heartbeat": [
      { body: stored() },
      { status: 500, body: { detail: "The hub could not answer." } },
    ],
    "POST /api/settings/heartbeat/test": { body: { ok: true, problem: null } },
  });
  await screen.findByText("Address set");
  press("Send a test ping");
  expect(
    await screen.findByText("The last ping could not be read again."),
  ).toBeInTheDocument();
  expect(screen.getByText("Answered")).toBeInTheDocument();
});

test("a test ping shows the answer", async () => {
  await openPage({
    "GET /api/settings/heartbeat": {
      body: stored({ last_ms: PINGED, ok: true }),
    },
    "POST /api/settings/heartbeat/test": { body: { ok: true, problem: null } },
  });
  await screen.findByText("Address set");
  press("Send a test ping");
  await waitFor(() => {
    expect(screen.getAllByText("Answered")).toHaveLength(2);
  });
});

test("a test ping shows the problem", async () => {
  await openPage({
    "GET /api/settings/heartbeat": { body: stored() },
    "POST /api/settings/heartbeat/test": {
      body: { ok: false, problem: "The monitor could not be reached." },
    },
  });
  await screen.findByText("Address set");
  press("Send a test ping");
  expect(
    await screen.findByText("The monitor could not be reached."),
  ).toBeInTheDocument();
});

test("a test ping the hub refuses shows its sentence", async () => {
  await openPage({
    "GET /api/settings/heartbeat": { body: stored() },
    "POST /api/settings/heartbeat/test": {
      status: 409,
      body: { detail: "No heartbeat address is set." },
    },
  });
  await screen.findByText("Address set");
  press("Send a test ping");
  expect(
    await screen.findByText("No heartbeat address is set."),
  ).toBeInTheDocument();
});

test("shows the last ping", async () => {
  await openPage({
    "GET /api/settings/heartbeat": {
      body: stored({ last_ms: PINGED, ok: true }),
    },
  });
  await screen.findByText("Last ping");
  expect(screen.getByText(clock(PINGED))).toBeInTheDocument();
  expect(screen.getByText("Answered")).toBeInTheDocument();
});

test("shows why the last ping failed as text", async () => {
  await openPage({
    "GET /api/settings/heartbeat": {
      body: stored({
        last_ms: PINGED,
        ok: false,
        problem: "<b>The monitor</b> did not answer within 10 seconds.",
        failing_since_ms: PINGED,
      }),
    },
  });
  expect(
    await screen.findByText(
      "<b>The monitor</b> did not answer within 10 seconds.",
    ),
  ).toBeInTheDocument();
});

test("says when no ping has been sent", async () => {
  await openPage({ "GET /api/settings/heartbeat": { body: stored() } });
  expect(
    await screen.findByText("No ping has been sent yet."),
  ).toBeInTheDocument();
});

test("explains the heartbeat", async () => {
  await openPage({
    "GET /api/settings/heartbeat": { body: stored({ url_set: false }) },
  });
  expect(
    await screen.findByText(/After every pass Panoptes sends one request/),
  ).toBeInTheDocument();
  expect(screen.getByText(/is never shown again/)).toBeInTheDocument();
  expect(screen.getByText(/redirect is not followed/)).toBeInTheDocument();
});

test("says so when the heartbeat cannot be read", async () => {
  await openPage({
    "GET /api/settings/heartbeat": {
      status: 500,
      body: { detail: "The hub could not read the heartbeat." },
    },
  });
  expect(
    await screen.findByText("The hub could not read the heartbeat."),
  ).toBeInTheDocument();
});

test("draws the heartbeat this session last read while it reads again", async () => {
  keep("/api/settings/heartbeat", stored());
  await openPage({ "GET /api/settings/heartbeat": { hang: true } });
  expect(await screen.findByText("Address set")).toBeInTheDocument();
});

test("an address being typed is kept when the hub's fresh answer has one stored", async () => {
  keep("/api/settings/heartbeat", stored({ url_set: false }));
  const late = held({ body: stored() });
  const api = await openPage({
    "GET /api/settings/heartbeat": late.reply,
    "PUT /api/settings/heartbeat": { body: stored() },
  });
  fireEvent.input(screen.getByLabelText("Heartbeat address"), {
    target: { value: ADDRESS },
  });
  late.release();
  await screen.findByRole("button", { name: "Keep the current address" });
  expect(screen.getByLabelText("Heartbeat address")).toHaveValue(ADDRESS);
  press("Save");
  await screen.findByText("Address set");
  expect(api.to("PUT /api/settings/heartbeat")[0]?.body).toEqual({
    url: ADDRESS,
  });
  expect(kept("/api/settings/heartbeat")).toBeUndefined();
});

test("an address waiting its turn is sent though its page is left", async () => {
  const api = await openPage({
    "GET /api/settings/heartbeat": { body: stored({ url_set: false }) },
    "PUT /api/settings/heartbeat": { body: stored() },
  });
  const input = await screen.findByLabelText("Heartbeat address");
  const before = held({});
  void inTurn(() => before.reply.after as Promise<unknown>);
  fireEvent.input(input, { target: { value: ADDRESS } });
  press("Save");
  cleanup();
  before.release();
  await waitFor(() => {
    expect(api.to("PUT /api/settings/heartbeat")[0]?.body).toEqual({
      url: ADDRESS,
    });
  });
});

test("a page the hub does not answer again behind an earlier change says that it may be old", async () => {
  const before = held({});
  void inTurn(() => before.reply.after as Promise<unknown>);
  const fetched = await openPage({
    "GET /api/settings/heartbeat": [
      { body: stored() },
      { hang: true },
      { body: stored() },
    ],
  });
  await screen.findByText("Address set");
  const words = () => document.querySelector(".unsaved-place")?.textContent;
  expect(words()).toBe("Saving an earlier change…");
  vi.useFakeTimers();
  before.release();
  await act(() => vi.advanceTimersByTimeAsync(30_001).then(() => undefined));
  expect(words()).toContain(
    "The hub did not answer, so this page may be out of date.",
  );
  expect(fetched.to("GET /api/settings/heartbeat")).toHaveLength(2);
  press("Try again");
  await act(() => vi.advanceTimersByTimeAsync(1).then(() => undefined));
  expect(fetched.to("GET /api/settings/heartbeat")).toHaveLength(3);
  expect(words()).toBe("");
});

const TYPE_AGAIN =
  "The hub did not answer, so the address may not be saved. Type it again.";

test.each([
  ["had not taken", false],
  ["had taken", true],
])(
  "an address with no answer has to be typed again if the hub %s it",
  async (_, taken) => {
    await openPage({
      "GET /api/settings/heartbeat": [
        { body: stored({ url_set: false }) },
        { body: stored({ url_set: taken }) },
      ],
      "PUT /api/settings/heartbeat": { hang: true },
    });
    const input = await screen.findByLabelText("Heartbeat address");
    vi.useFakeTimers();
    fireEvent.input(input, { target: { value: ADDRESS } });
    press("Save");
    await act(() => vi.advanceTimersByTimeAsync(30_001).then(() => undefined));
    if (taken) {
      expect(screen.getByText("Address set")).toBeInTheDocument();
      expect(screen.queryByText(TYPE_AGAIN)).toBeNull();
    } else {
      expect(screen.getByRole("alert")).toHaveTextContent(TYPE_AGAIN);
      expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    }
  },
);
