import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import { App } from "../app";
import { keep, kept } from "../kept";
import {
  barReleased,
  fill,
  held,
  press,
  saveSentence,
  signedInRoutes,
  selectsOutOfSystem,
  stubApi,
} from "../test-helpers";
import { inTurn } from "../unsaved";

const PASSWORD = "not-a-real-password";
const USER_KEY = "test-user-not-real";
const APP_TOKEN = "test-token-not-real";

type Routes = Parameters<typeof stubApi>[0];

function channel(overrides: Record<string, unknown> = {}) {
  return {
    id: 1,
    name: "Phone",
    kind: "pushover",
    alerts: true,
    digest: false,
    notices: true,
    enabled: true,
    address_set: true,
    ...overrides,
  };
}

function settings(overrides: Record<string, unknown> = {}) {
  return {
    base_url: null,
    alerts_per_hour: 4,
    cool_down_minutes: 30,
    digest_time: "08:00",
    digest_timezone: "",
    all_clear: true,
    ...overrides,
  };
}

function body(overrides: Record<string, unknown> = {}) {
  return {
    settings: settings(),
    channels: [channel()],
    dry_run: false,
    ...overrides,
  };
}

function delivery(overrides: Record<string, unknown> = {}) {
  return {
    id: 7,
    created_ms: Date.now() - 60_000,
    kind: "alert",
    title: "web is restarting",
    channel: "Phone",
    status: "sent",
    attempts: 1,
    sent_ms: Date.now() - 50_000,
    error: null,
    ...overrides,
  };
}

// A list is the hub's answers in turn, for a page that reads it again.
async function openPage(
  found: unknown = body(),
  extra: Routes = {},
  deliveries: unknown[] = [],
) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/settings/notifications": Array.isArray(found)
        ? (found as { body: unknown }[])
        : { body: found },
      "GET /api/settings/notifications/deliveries": { body: { deliveries } },
      ...extra,
    }),
  );
  window.history.replaceState(null, "", "/settings/notifications");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Notifications" });
  await screen.findByRole("heading", { level: 2, name: "Add a channel" });
  return fetched;
}

function channelRow(name: string): HTMLElement {
  const list = screen.getByRole("list", { name: "Channels" });
  const row = within(list)
    .getAllByRole("listitem")
    .find((item) => within(item).queryByText(name) !== null);
  if (row === undefined) throw new Error(`no channel row for ${name}`);
  return row;
}

afterEach(() => {
  vi.restoreAllMocks();
});

test("lists channels with a stored address and never the address", async () => {
  await openPage(
    body({
      channels: [
        channel(),
        channel({
          id: 2,
          name: "Mail",
          kind: "email",
          alerts: false,
          digest: true,
          notices: false,
        }),
        channel({
          id: 3,
          name: "Chat",
          kind: "apprise",
          digest: true,
          address_set: false,
        }),
      ],
    }),
  );
  const phone = channelRow("Phone");
  expect(within(phone).getByText("Pushover")).toBeInTheDocument();
  expect(
    within(phone).getByText("Alerts and system notices"),
  ).toBeInTheDocument();
  // A stored address is a ruled row, as a stored key is, with its actions.
  const stored = within(phone).getByText("An address is stored.");
  const secret = stored.closest(".set-secret") as HTMLElement;
  expect(secret).not.toBeNull();
  expect(
    within(secret).getByText("It is sealed on the hub and never shown again."),
  ).toBeInTheDocument();
  expect(
    within(secret)
      .getAllByRole("button")
      .map((b) => b.textContent),
  ).toEqual(["Replace address", "Remove"]);
  const mail = channelRow("Mail");
  expect(within(mail).getByText("Email")).toBeInTheDocument();
  expect(within(mail).getByText("The digest")).toBeInTheDocument();
  const chat = channelRow("Chat");
  expect(within(chat).getByText("Apprise")).toBeInTheDocument();
  expect(
    within(chat).getByText("Alerts, the digest and system notices"),
  ).toBeInTheDocument();
  expect(within(chat).getByText("No address")).toHaveClass("state", "s-needs");
  // Without an address there is no stored row; its actions stay with the rest.
  expect(chat.querySelector(".set-secret")).toBeNull();
  expect(
    within(chat).getByRole("button", { name: "Replace address of Chat" }),
  ).toBeInTheDocument();
});

test("a browser's channel can be removed but never given an address", async () => {
  await openPage(
    body({ channels: [channel({ id: 4, name: "iPhone", kind: "webpush" })] }),
  );
  const row = channelRow("iPhone");
  expect(within(row).getByText("Browser")).toBeInTheDocument();
  expect(
    within(row).getByText("Notifications go to a browser."),
  ).toBeInTheDocument();
  expect(
    within(row.querySelector(".set-secret") as HTMLElement)
      .getAllByRole("button")
      .map((b) => b.textContent),
  ).toEqual(["Remove"]);
  expect(
    within(row).queryByRole("button", { name: /Replace address/ }),
  ).toBeNull();
});

test("the page says when this browser cannot take notifications", async () => {
  await openPage();
  // The tests' page is not served over HTTPS.
  expect(
    await screen.findByText(
      "This browser offers notifications only to a hub served over HTTPS, as for passkeys.",
    ),
  ).toBeInTheDocument();
});

test("adds an email channel and empties the password field", async () => {
  const added = channel({
    id: 4,
    name: "Mail",
    kind: "email",
    alerts: true,
    digest: true,
    notices: true,
  });
  const fetched = await openPage(
    [{ body: body({ channels: [] }) }, { body: body({ channels: [added] }) }],
    {
      "POST /api/settings/notifications/channels": { status: 201, body: added },
    },
  );
  const form = screen.getByRole("form", { name: "Add a channel" });
  fireEvent.click(within(form).getByLabelText("Email"));
  expect(within(form).getByLabelText("Security")).toHaveClass("select");
  expect(selectsOutOfSystem()).toEqual([]);
  fill("Name", "Mail");
  fill("Server", "smtp.example.org");
  fill("Port", "587");
  fill("User name", "owner");
  fill("Password", PASSWORD);
  fill("Sender", "panoptes@example.org");
  fill("Recipient", "owner@example.org");
  // The name the mail arrives from starts as Panoptes, and goes with the rest of the form.
  expect(screen.getByLabelText("Sender name")).toHaveValue("Panoptes");
  fill("Sender name", "  Panoptes Alerts ");
  expect(screen.getByLabelText("Password")).toHaveAttribute("type", "password");
  expect(screen.getByLabelText("Password")).toHaveAttribute(
    "autocomplete",
    "off",
  );
  press("Add channel");
  expect(await screen.findByText("Mail is added.")).toBeInTheDocument();
  expect(screen.getByText("An address is stored.")).toBeInTheDocument();
  // The created channel joins the list without the page reading it again.
  expect(fetched.to("GET /api/settings/notifications")).toHaveLength(1);
  expect(
    fetched.to("POST /api/settings/notifications/channels")[0]?.body,
  ).toEqual({
    name: "Mail",
    kind: "email",
    alerts: true,
    digest: true,
    notices: true,
    email: {
      host: "smtp.example.org",
      port: 587,
      security: "starttls",
      username: "owner",
      password: PASSWORD,
      sender: "panoptes@example.org",
      recipient: "owner@example.org",
      sender_name: "Panoptes Alerts",
    },
  });
  for (const input of document.querySelectorAll("input")) {
    expect(input.value).not.toBe(PASSWORD);
  }
  expect(document.body.innerHTML).not.toContain(PASSWORD);
  expect(screen.getByLabelText("Name")).toHaveValue("");
  // The next channel starts from the default again.
  expect(screen.getByLabelText("Sender name")).toHaveValue("Panoptes");
});

test("an email address is replaced with the default sender name offered", async () => {
  const mail = channel({ name: "Mail", kind: "email" });
  const fetched = await openPage(body({ channels: [mail] }), {
    "PUT /api/settings/notifications/channels/1/address": { status: 204 },
  });
  press("Replace address of Mail");
  const row = channelRow("Mail");
  // The stored name is sealed and never shown; Panoptes is the default, not what is stored.
  expect(within(row).getByLabelText("Sender name")).toHaveValue("Panoptes");
  for (const [label, value] of [
    ["Server", "smtp.example.org"],
    ["Port", "587"],
    ["Sender", "panoptes@example.org"],
    ["Recipient", "owner@example.org"],
  ] as const) {
    fireEvent.input(within(row).getByLabelText(label), { target: { value } });
  }
  fireEvent.click(within(row).getByRole("button", { name: "Replace address" }));
  expect(
    await screen.findByText("The address is replaced."),
  ).toBeInTheDocument();
  expect(
    fetched.to("PUT /api/settings/notifications/channels/1/address")[0]?.body,
  ).toEqual({
    email: {
      host: "smtp.example.org",
      port: 587,
      security: "starttls",
      username: "",
      password: "",
      sender: "panoptes@example.org",
      recipient: "owner@example.org",
      sender_name: "Panoptes",
    },
  });
});

test("adds a Pushover channel and an Apprise URL with their secrets emptied", async () => {
  const phone = channel();
  const chat = channel({ id: 2, name: "Chat", kind: "apprise" });
  const fetched = await openPage(
    [
      { body: body({ channels: [] }) },
      { body: body({ channels: [phone] }) },
      { body: body({ channels: [phone, chat] }) },
    ],
    {
      "POST /api/settings/notifications/channels": (call) => ({
        status: 201,
        body: (call.body as { kind: string }).kind === "apprise" ? chat : phone,
      }),
    },
  );
  const form = screen.getByRole("form", { name: "Add a channel" });
  fireEvent.click(within(form).getByLabelText("Pushover"));
  fill("Name", "Phone");
  fill("User key", USER_KEY);
  fill("App token", APP_TOKEN);
  fireEvent.change(screen.getByLabelText("Priority"), {
    target: { value: "1" },
  });
  press("Add channel");
  await screen.findByText("An address is stored.");
  expect(
    fetched.to("POST /api/settings/notifications/channels")[0]?.body,
  ).toMatchObject({
    kind: "pushover",
    pushover: {
      user_key: USER_KEY,
      app_token: APP_TOKEN,
      device: null,
      priority: 1,
    },
  });
  expect(screen.getByLabelText("User key")).toHaveValue("");
  expect(screen.getByLabelText("App token")).toHaveValue("");

  fireEvent.click(within(form).getByLabelText("Other"));
  fill("Name", "Chat");
  const url = `json://owner:${PASSWORD}@example.org/hook`;
  fill("Apprise URL", url);
  expect(screen.getByLabelText("Apprise URL")).toHaveAttribute(
    "type",
    "password",
  );
  press("Add channel");
  await screen.findByText("Chat");
  expect(
    fetched.to("POST /api/settings/notifications/channels")[1]?.body,
  ).toMatchObject({ kind: "apprise", url });
  expect(screen.getByLabelText("Apprise URL")).toHaveValue("");
  expect(document.body.innerHTML).not.toContain(PASSWORD);
});

test("refuses a channel with no assignment before sending", async () => {
  const fetched = await openPage(body({ channels: [] }));
  const form = screen.getByRole("form", { name: "Add a channel" });
  fill("Name", "Chat");
  fireEvent.click(within(form).getByLabelText("Other"));
  fireEvent.click(within(form).getByLabelText("Alerts"));
  fireEvent.click(within(form).getByLabelText("The digest"));
  fireEvent.click(within(form).getByLabelText("System notices"));
  press("Add channel");
  expect(
    await screen.findByText(
      "Choose at least one of alerts, the digest and system notices.",
    ),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/settings/notifications/channels")).toHaveLength(
    0,
  );
});

test("a refused sender name is shown under its field", async () => {
  await openPage(body({ channels: [] }), {
    "POST /api/settings/notifications/channels": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: { "email.sender_name": "Must be at most 60 characters." },
      },
    },
  });
  fill("Name", "Mail");
  fill("Sender name", "Panoptes: hub");
  press("Add channel");
  const sentence = await screen.findByText("Must be at most 60 characters.");
  expect(sentence).toBeInTheDocument();
  expect(screen.getByLabelText("Sender name")).toHaveAccessibleDescription(
    /Must be at most 60 characters\./,
  );
});

test("a refused channel shows each field's sentence", async () => {
  await openPage(body({ channels: [] }), {
    "POST /api/settings/notifications/channels": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: {
          name: "A channel with this name exists.",
          url: "The channel's address is not one Panoptes can use.",
        },
      },
    },
  });
  const form = screen.getByRole("form", { name: "Add a channel" });
  fireEvent.click(within(form).getByLabelText("Other"));
  fill("Name", "Chat");
  fill("Apprise URL", "not a url");
  press("Add channel");
  expect(
    await screen.findByText("A channel with this name exists."),
  ).toBeInTheDocument();
  expect(
    screen.getByText("The channel's address is not one Panoptes can use."),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("Apprise URL")).toHaveValue("");
  expect(screen.getByLabelText("Name")).toHaveValue("Chat");
});

test("send test shows the hub's sentence as text", async () => {
  const fetched = await openPage(body(), {
    "POST /api/settings/notifications/channels/1/test": {
      body: { outcome: "failed", sentence: "<b>x</b>" },
    },
  });
  press("Send test to Phone");
  const result = await screen.findByText("Not sent: <b>x</b>");
  expect(result).toBeInTheDocument();
  expect(
    within(channelRow("Phone")).queryByText("x", { selector: "b" }),
  ).not.toBeInTheDocument();
  // A test makes a delivery, so the table is read again.
  expect(
    fetched.to("GET /api/settings/notifications/deliveries").length,
  ).toBeGreaterThan(1);
});

test.each([
  ["sent", "The test was sent."],
  [
    "logged",
    "Dry run is on, so the test was written to the hub's log instead of being sent.",
  ],
] as const)("send test words the %s outcome", async (outcome, words) => {
  await openPage(body(), {
    "POST /api/settings/notifications/channels/1/test": {
      body: { outcome, sentence: null },
    },
  });
  press("Send test to Phone");
  expect(await screen.findByText(words)).toBeInTheDocument();
});

test("replace address after confirming", async () => {
  const fetched = await openPage(body(), {
    "PUT /api/settings/notifications/channels/1/address": { status: 204 },
  });
  press("Replace address of Phone");
  const row = channelRow("Phone");
  expect(
    within(row).getByRole("group", { name: "Replace the address of Phone?" }),
  ).toBeInTheDocument();
  fill("User key", USER_KEY);
  fill("App token", APP_TOKEN);
  expect(
    fetched.to("PUT /api/settings/notifications/channels/1/address"),
  ).toHaveLength(0);
  fireEvent.click(within(row).getByRole("button", { name: "Replace address" }));
  expect(
    await screen.findByText("The address is replaced."),
  ).toBeInTheDocument();
  expect(
    fetched.to("PUT /api/settings/notifications/channels/1/address")[0]?.body,
  ).toEqual({
    pushover: {
      user_key: USER_KEY,
      app_token: APP_TOKEN,
      device: null,
      priority: 0,
    },
  });
  expect(screen.queryByLabelText("User key")).not.toBeInTheDocument();
  expect(document.body.innerHTML).not.toContain(USER_KEY);
});

test("a restored channel says to type its address, and is on once it is typed", async () => {
  const restored = channel({ enabled: false, address_set: false });
  const fetched = await openPage(
    [
      { body: body({ channels: [restored] }) },
      { body: body({ channels: [channel()] }) },
    ],
    { "PUT /api/settings/notifications/channels/1/address": { status: 204 } },
  );
  const row = channelRow("Phone");
  expect(
    within(row).getByText(
      "No address is stored. Type one under Replace address to use this channel.",
    ),
  ).toBeInTheDocument();
  // Turning it on before its address is typed is refused, so the page does not offer it.
  expect(within(row).queryByText(/Turn it on again/)).not.toBeInTheDocument();
  expect(within(row).queryByText(/cannot be opened/)).not.toBeInTheDocument();
  press("Replace address of Phone");
  fill("User key", USER_KEY);
  fill("App token", APP_TOKEN);
  fireEvent.click(within(row).getByRole("button", { name: "Replace address" }));
  expect(
    await screen.findByText("The address is replaced."),
  ).toBeInTheDocument();
  // The hub turns a restored channel on as its address arrives, and the page reads it again.
  await waitFor(() => {
    expect(within(channelRow("Phone")).queryByText("Turned off")).toBeNull();
  });
  expect(fetched.to("GET /api/settings/notifications")).toHaveLength(2);
});

test("a refused address is emptied and says why", async () => {
  await openPage(body(), {
    "PUT /api/settings/notifications/channels/1/address": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: {
          "pushover.user_key":
            "Must be 1 to 64 letters, digits or symbols, with no spaces.",
        },
      },
    },
  });
  press("Replace address of Phone");
  fill("User key", "has space");
  fill("App token", APP_TOKEN);
  const row = channelRow("Phone");
  fireEvent.click(within(row).getByRole("button", { name: "Replace address" }));
  expect(
    await screen.findByText(
      "Must be 1 to 64 letters, digits or symbols, with no spaces.",
    ),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("User key")).toHaveValue("");
  expect(screen.getByLabelText("App token")).toHaveValue("");
});

test("remove after confirming", async () => {
  const fetched = await openPage(body(), {
    "DELETE /api/settings/notifications/channels/1": { status: 204 },
  });
  press("Remove Phone");
  expect(
    fetched.to("DELETE /api/settings/notifications/channels/1"),
  ).toHaveLength(0);
  const row = channelRow("Phone");
  expect(
    within(row).getByRole("group", { name: "Remove Phone?" }),
  ).toBeInTheDocument();
  fireEvent.click(
    within(row).getByRole("button", { name: "Remove the channel" }),
  );
  expect(
    await screen.findByText("No channel yet. Add one below."),
  ).toBeInTheDocument();
  expect(
    fetched.to("DELETE /api/settings/notifications/channels/1"),
  ).toHaveLength(1);
});

test("after a removal the focus goes to the row now in its place", async () => {
  await openPage(
    body({ channels: [channel(), channel({ id: 2, name: "Mail" })] }),
    { "DELETE /api/settings/notifications/channels/1": { status: 204 } },
  );
  press("Remove Phone");
  fireEvent.click(screen.getByRole("button", { name: "Remove the channel" }));
  await waitFor(() => {
    expect(
      screen.getByRole("button", { name: "Send test to Mail" }),
    ).toHaveFocus();
  });
});

test("after the last removal the focus goes to the empty list", async () => {
  await openPage(body(), {
    "DELETE /api/settings/notifications/channels/1": { status: 204 },
  });
  press("Remove Phone");
  fireEvent.click(screen.getByRole("button", { name: "Remove the channel" }));
  await waitFor(() => {
    expect(screen.getByText("No channel yet. Add one below.")).toHaveFocus();
  });
});

test("a turned-off channel can be turned on again", async () => {
  const fetched = await openPage(
    body({ channels: [channel({ enabled: false })] }),
    {
      "PATCH /api/settings/notifications/channels/1": (call) => ({
        body: channel({
          enabled: false,
          ...(call.body as Record<string, unknown>),
        }),
      }),
    },
  );
  const row = channelRow("Phone");
  expect(within(row).getByText("Turned off")).toBeInTheDocument();
  press("Change assignment of Phone");
  const use = within(row).getByLabelText("Use this channel");
  expect(use).not.toBeChecked();
  fireEvent.click(use);
  fireEvent.click(within(row).getByRole("button", { name: "Save assignment" }));
  await waitFor(() => {
    expect(within(row).queryByText("Turned off")).not.toBeInTheDocument();
  });
  expect(
    fetched.to("PATCH /api/settings/notifications/channels/1")[0]?.body,
  ).toEqual({
    alerts: true,
    digest: false,
    notices: true,
    enabled: true,
  });
});

test("the digest time is a time picker in whole minutes", async () => {
  await openPage();
  const field = screen.getByLabelText("Digest time");
  expect(field).toHaveAttribute("type", "time");
  expect(field).toHaveAttribute("step", "60");
  expect(field).toHaveValue("08:00");
});

test("cancelling a removal keeps the channel", async () => {
  const fetched = await openPage(body());
  press("Remove Phone");
  press("Cancel");
  expect(
    screen.queryByRole("group", { name: "Remove Phone?" }),
  ).not.toBeInTheDocument();
  expect(channelRow("Phone")).toBeInTheDocument();
  expect(
    fetched.to("DELETE /api/settings/notifications/channels/1"),
  ).toHaveLength(0);
});

test("changes a channel's assignment", async () => {
  const fetched = await openPage(body(), {
    "PATCH /api/settings/notifications/channels/1": (call) => ({
      body: channel(call.body as Record<string, unknown>),
    }),
  });
  press("Change assignment of Phone");
  const row = channelRow("Phone");
  fireEvent.click(within(row).getByLabelText("The digest"));
  fireEvent.click(within(row).getByLabelText("System notices"));
  fireEvent.click(within(row).getByRole("button", { name: "Save assignment" }));
  expect(
    await within(row).findByText("Alerts and the digest"),
  ).toBeInTheDocument();
  expect(
    fetched.to("PATCH /api/settings/notifications/channels/1")[0]?.body,
  ).toEqual({
    alerts: true,
    digest: true,
    notices: false,
  });
});

test("saves only the changed settings", async () => {
  const fetched = await openPage(body(), {
    "PATCH /api/settings/notifications": (call) => ({
      body: body({ settings: settings(call.body as Record<string, unknown>) }),
    }),
  });
  fill("Cool-down in minutes", "10");
  press("Save");
  await waitFor(() => {
    expect(saveSentence("Alerts")).toBe("Saved.");
  });
  expect(fetched.to("PATCH /api/settings/notifications")[0]?.body).toEqual({
    cool_down_minutes: 10,
  });

  fill("Digest time", "07:30");
  fireEvent.change(screen.getByLabelText("Time zone"), {
    target: { value: "Europe/London" },
  });
  fireEvent.click(
    screen.getByLabelText("Send a digest on a day with nothing to report"),
  );
  press("Save");
  await waitFor(() => {
    expect(saveSentence("Digest")).toBe("Saved.");
  });
  expect(fetched.to("PATCH /api/settings/notifications")[1]?.body).toEqual({
    digest_time: "07:30",
    digest_timezone: "Europe/London",
    all_clear: false,
  });
});

test("an emptied base URL is sent as none", async () => {
  const fetched = await openPage(
    body({ settings: settings({ base_url: "https://panoptes.example.org" }) }),
    {
      "PATCH /api/settings/notifications": (call) => ({
        body: body({
          settings: settings(call.body as Record<string, unknown>),
        }),
      }),
    },
  );
  expect(screen.getByLabelText("Hub address")).toHaveValue(
    "https://panoptes.example.org",
  );
  expect(
    screen.getByText(
      "The address the hub is reached at, for the link to an issue in a message. Leave empty for no link.",
    ),
  ).toBeInTheDocument();
  fill("Hub address", "  ");
  press("Save");
  await waitFor(() => {
    expect(saveSentence("Alerts")).toBe("Saved.");
  });
  expect(fetched.to("PATCH /api/settings/notifications")[0]?.body).toEqual({
    base_url: null,
  });
});

test("with nothing changed there is nothing to save", async () => {
  await openPage();
  expect(saveSentence("Digest")).toBe("");
  expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
});

test("one bar speaks for both forms, and each says when it is saved", async () => {
  const fetched = await openPage(body(), {
    "PATCH /api/settings/notifications": (call) => ({
      body: body({ settings: settings(call.body as Record<string, unknown>) }),
    }),
  });
  fill("Cool-down in minutes", "10");
  expect(saveSentence()).toBe("Changes are not saved yet");
  press("Save");
  await waitFor(() => {
    expect(saveSentence("Alerts")).toBe("Saved.");
  });
  expect(saveSentence("Digest")).toBe("");
  fill("Alerts an hour", "7");
  fill("Digest time", "07:30");
  expect(saveSentence()).toBe("Changes in 2 forms are not saved yet");
  press("Save");
  await waitFor(() => {
    expect(saveSentence("Digest")).toBe("Saved.");
  });
  expect(fetched.to("PATCH /api/settings/notifications")).toHaveLength(3);
});

const REFUSED = {
  status: 422,
  body: {
    detail: "Some settings are not valid.",
    fields: { alerts_per_hour: "Must be a whole number from 1 to 60." },
  },
};

test("a form the hub refuses keeps the bar and its message while the other is saved", async () => {
  await openPage(body(), {
    "PATCH /api/settings/notifications": (call) =>
      "digest_time" in (call.body as Record<string, unknown>)
        ? { body: body({ settings: settings({ digest_time: "07:30" }) }) }
        : REFUSED,
  });
  fill("Alerts an hour", "99");
  fill("Digest time", "07:30");
  press("Save");
  expect(
    await screen.findByText("Must be a whole number from 1 to 60."),
  ).toBeInTheDocument();
  await waitFor(() => {
    expect(saveSentence()).toBe("Changes are not saved yet");
  });
  expect(
    within(screen.getByRole("region", { name: "Digest" })).getByRole("status"),
  ).toHaveTextContent("Saved.");
  expect(screen.getByLabelText("Alerts an hour")).toHaveValue("99");

  await barReleased();
  press("Discard");
  expect(screen.getByLabelText("Alerts an hour")).toHaveValue("4");
  expect(screen.getByLabelText("Digest time")).toHaveValue("07:30");
  expect(screen.queryByText("Must be a whole number from 1 to 60.")).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
});

// The hub keeps both forms' settings in one row, which each change reads and
// writes back whole: of two on their way together, one would undo the other.
function oneAtATime(alerts: Parameters<typeof held>[0]) {
  const first = held(alerts);
  return {
    release: first.release,
    routes: {
      "PATCH /api/settings/notifications": [
        first.reply,
        {
          body: body({
            settings: settings({ alerts_per_hour: 7, digest_time: "07:30" }),
          }),
        },
      ],
    },
  };
}

const TAKEN = { body: body({ settings: settings({ alerts_per_hour: 7 }) }) };

function changeBoth() {
  fill("Alerts an hour", "7");
  fill("Digest time", "07:30");
}

function submitWithEnter(part: string) {
  const button = screen
    .getByRole("region", { name: part })
    .querySelector('button[type="submit"]');
  fireEvent.click(button as HTMLButtonElement);
}

// Long enough for a request that did not wait to have gone.
async function aMoment() {
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
}

test.each([
  [
    "the bar's Save",
    () => {
      press("Save");
    },
  ],
  [
    "Enter in each",
    () => {
      submitWithEnter("Alerts");
      submitWithEnter("Digest");
    },
  ],
])(
  "with %s, the second form is sent only once the first is answered",
  async (_, save) => {
    const hub = oneAtATime(TAKEN);
    const fetched = await openPage(body(), hub.routes);
    changeBoth();
    save();
    const sent = () =>
      fetched.to("PATCH /api/settings/notifications").map((call) => call.body);
    await aMoment();
    expect(sent()).toEqual([{ alerts_per_hour: 7 }]);
    hub.release();
    await waitFor(() => {
      expect(saveSentence("Digest")).toBe("Saved.");
    });
    expect(saveSentence("Alerts")).toBe("Saved.");
    expect(sent()).toEqual([{ alerts_per_hour: 7 }, { digest_time: "07:30" }]);
    expect(screen.getByLabelText("Alerts an hour")).toHaveValue("7");
    expect(screen.getByLabelText("Digest time")).toHaveValue("07:30");
  },
);

test("a first form the hub refuses still lets the second be sent, after it", async () => {
  const hub = oneAtATime(REFUSED);
  const fetched = await openPage(body(), hub.routes);
  changeBoth();
  press("Save");
  await aMoment();
  expect(fetched.to("PATCH /api/settings/notifications")).toHaveLength(1);
  hub.release();
  expect(
    await screen.findByText("Must be a whole number from 1 to 60."),
  ).toBeInTheDocument();
  await waitFor(() => {
    expect(fetched.to("PATCH /api/settings/notifications")).toHaveLength(2);
  });
});

test("what another device changed in one form does not mark it changed when the other is saved", async () => {
  await openPage(body(), {
    "PATCH /api/settings/notifications": {
      body: body({
        settings: settings({ alerts_per_hour: 9, digest_time: "07:30" }),
      }),
    },
  });
  fill("Digest time", "07:30");
  press("Save");
  await waitFor(() => {
    expect(saveSentence("Digest")).toBe("Saved.");
  });
  expect(saveSentence("Alerts")).toBe("");
});

test("Discard puts the digest's time, zone and tick box back", async () => {
  const fetched = await openPage();
  const time = screen.getByLabelText<HTMLInputElement>("Digest time");
  const zone = screen.getByLabelText<HTMLSelectElement>("Time zone");
  const box = screen.getByLabelText<HTMLInputElement>(
    "Send a digest on a day with nothing to report",
  );
  const was = [time.value, zone.value, box.checked];
  const other = [...zone.options].find((one) => one.value !== zone.value);
  fill("Digest time", "07:31");
  fireEvent.change(zone, { target: { value: other?.value } });
  fireEvent.click(box);
  await waitFor(() => {
    expect([time.value, zone.value, box.checked]).toEqual([
      "07:31",
      other?.value,
      !was[2],
    ]);
  });
  press("Discard");
  expect([time.value, zone.value, box.checked]).toEqual(was);
  expect(saveSentence("Digest")).toBe("");
  expect(fetched.to("PATCH /api/settings/notifications")).toHaveLength(0);
});

test("shows a refusal per field", async () => {
  await openPage(body(), {
    "PATCH /api/settings/notifications": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: { alerts_per_hour: "Must be a whole number from 1 to 60." },
      },
    },
  });
  fill("Alerts an hour", "99");
  press("Save");
  expect(
    await screen.findByText("Must be a whole number from 1 to 60."),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("Alerts an hour")).toHaveAttribute(
    "aria-invalid",
    "true",
  );
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Some settings are not valid.",
  );
});

test("offers the hub's own time zone first and keeps one the browser lacks", async () => {
  await openPage(body({ settings: settings({ digest_timezone: "UTC" }) }));
  const zone = screen.getByLabelText("Time zone");
  const options = within(zone).getAllByRole("option");
  expect(options[0]).toHaveTextContent("The hub's own time zone");
  expect(options[0]).toHaveValue("");
  expect(zone).toHaveValue("UTC");
  expect(
    options.some((o) => (o as HTMLOptionElement).value === "Europe/London"),
  ).toBe(true);
});

test("a browser without the list of time zones gets a text field", async () => {
  vi.spyOn(Intl, "supportedValuesOf").mockImplementation(() => {
    throw new RangeError("unsupported");
  });
  await openPage(
    body({ settings: settings({ digest_timezone: "Europe/Paris" }) }),
  );
  const zone = screen.getByLabelText("Time zone");
  expect(zone.tagName).toBe("INPUT");
  expect(zone).toHaveValue("Europe/Paris");
});

test("deliveries table shows Failed with its error", async () => {
  await openPage(body(), {}, [
    delivery({
      id: 9,
      status: "failed",
      attempts: 6,
      sent_ms: null,
      error: "The channel did not answer in time.",
    }),
    delivery({ id: 8, status: "pending", attempts: 2, sent_ms: null }),
    delivery({
      id: 7,
      kind: "test",
      title: "Test",
      status: "logged",
      channel: null,
    }),
  ]);
  const table = await screen.findByRole("table", { name: "Recent deliveries" });
  const rows = within(table).getAllByRole("row");
  expect(within(rows[1] as HTMLElement).getByText("Failed")).toHaveClass(
    "state",
    "s-needs",
  );
  expect(within(rows[1] as HTMLElement).getByText("6")).toBeInTheDocument();
  expect(
    within(table).getByText("The channel did not answer in time."),
  ).toBeInTheDocument();
  expect(within(table).getByText("Waiting to retry")).toBeInTheDocument();
  expect(within(table).getByText("Logged (dry run)")).toBeInTheDocument();
  expect(within(table).getByText("A removed channel")).toBeInTheDocument();
});

test("a delivery's error is shown as text", async () => {
  await openPage(body(), {}, [
    delivery({
      status: "failed",
      attempts: 6,
      error: "<img src=x onerror=alert(1)>",
    }),
  ]);
  const table = await screen.findByRole("table", { name: "Recent deliveries" });
  expect(
    within(table).getByText("<img src=x onerror=alert(1)>"),
  ).toBeInTheDocument();
  expect(table.querySelector("img")).toBeNull();
});

test("no deliveries yet says so", async () => {
  await openPage();
  expect(
    await screen.findByText("Nothing has been sent yet."),
  ).toBeInTheDocument();
});

test("dry-run notice when on", async () => {
  await openPage(body({ dry_run: true }));
  expect(
    screen.getByText(
      "Dry run is on: notifications are written to the hub's log instead of being sent.",
    ),
  ).toBeInTheDocument();
});

test("no dry-run notice when off", async () => {
  await openPage();
  expect(screen.queryByText(/Dry run is on/)).not.toBeInTheDocument();
});

test("the settings list has Notifications under Telling you, and the page says what it is for", async () => {
  await openPage();
  const told = within(
    screen.getByRole("navigation", { name: "Settings" }),
  ).getByRole("list", { name: "Telling you" });
  expect(
    within(told).getByRole("link", { name: "Notifications" }),
  ).toHaveAttribute("href", "/settings/notifications");
  expect(
    screen.getByText(
      "Where alerts, the digest and system notices go, and when.",
    ),
  ).toBeInTheDocument();
});

test("a page that cannot load says why", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/settings/notifications": {
        status: 500,
        body: { detail: "The hub could not read its settings." },
      },
      "GET /api/settings/notifications/deliveries": {
        body: { deliveries: [] },
      },
    }),
  );
  window.history.replaceState(null, "", "/settings/notifications");
  render(<App />);
  expect(
    await screen.findByText("The hub could not read its settings."),
  ).toBeInTheDocument();
});

test("draws the channels this session last read while it reads again", async () => {
  keep("/api/settings/notifications", body());
  keep("/api/settings/notifications/deliveries", { deliveries: [] });
  stubApi(
    signedInRoutes({
      "GET /api/settings/notifications": { hang: true },
      "GET /api/settings/notifications/deliveries": { hang: true },
    }),
  );
  window.history.replaceState(null, "", "/settings/notifications");
  render(<App />);
  expect(
    await screen.findByRole("list", { name: "Channels" }),
  ).toBeInTheDocument();
});

// A hub that remembers its settings, and takes the first change only when it
// is let go.
function rememberingHub(hold = false) {
  let row = settings();
  const gate = held({});
  let first = true;
  const routes: Routes = {
    "GET /api/settings/notifications": () => ({
      body: body({ settings: row }),
    }),
    "PATCH /api/settings/notifications": (call) => {
      const after = { ...row, ...(call.body as Record<string, unknown>) };
      const reply = { body: body({ settings: after }) };
      if (!hold || !first) {
        row = after;
        return reply;
      }
      first = false;
      void gate.reply.after?.then(() => {
        row = after;
      });
      return { ...reply, after: gate.reply.after };
    },
  };
  return { routes, release: gate.release, row: () => row };
}

async function comeBack() {
  cleanup();
  render(<App />);
  await screen.findByLabelText("Digest time");
}

test("a page left after a save and opened again has nothing unsaved, and sends only what is then changed", async () => {
  const hub = rememberingHub();
  const fetched = await openPage(body(), hub.routes);
  fill("Alerts an hour", "8");
  press("Save");
  await waitFor(() => {
    expect(saveSentence("Alerts")).toBe("Saved.");
  });
  await comeBack();
  expect(screen.getByLabelText("Alerts an hour")).toHaveValue("8");
  await aMoment();
  expect(saveSentence("Alerts")).toBe("");
  fill("Digest time", "09:00");
  expect(saveSentence()).toBe("Changes are not saved yet");
  press("Save");
  await waitFor(() => {
    expect(saveSentence("Digest")).toBe("Saved.");
  });
  expect(
    fetched.to("PATCH /api/settings/notifications").map((call) => call.body),
  ).toEqual([{ alerts_per_hour: 8 }, { digest_time: "09:00" }]);
});

test("a field nobody touched follows the hub's fresh answer, and one being edited is left", async () => {
  keep("/api/settings/notifications", body());
  const late = held({
    body: body({
      settings: settings({ alerts_per_hour: 9, cool_down_minutes: 45 }),
    }),
  });
  await openPage(body(), { "GET /api/settings/notifications": late.reply });
  fill("Cool-down in minutes", "10");
  late.release();
  await waitFor(() => {
    expect(screen.getByLabelText("Alerts an hour")).toHaveValue("9");
  });
  expect(screen.getByLabelText("Cool-down in minutes")).toHaveValue("10");
  expect(saveSentence()).toBe("Changes are not saved yet");
  press("Discard");
  expect(screen.getByLabelText("Cool-down in minutes")).toHaveValue("45");
});

test("a save after coming back is the last the hub is sent, over what was still waiting", async () => {
  const hub = rememberingHub(true);
  const fetched = await openPage(body(), hub.routes);
  fill("Alerts an hour", "8");
  fill("Digest time", "09:00");
  press("Save");
  await comeBack();
  expect(screen.getByText("Saving an earlier change…")).toBeInTheDocument();
  fill("Digest time", "10:00");
  press("Save");
  await aMoment();
  expect(fetched.to("PATCH /api/settings/notifications")).toHaveLength(1);
  hub.release();
  await waitFor(() => {
    expect(saveSentence("Digest")).toBe("Saved.");
  });
  expect(
    fetched.to("PATCH /api/settings/notifications").map((call) => call.body),
  ).toEqual([
    { alerts_per_hour: 8 },
    { digest_time: "09:00" },
    { digest_time: "10:00" },
  ]);
  expect(hub.row()).toMatchObject({ alerts_per_hour: 8, digest_time: "10:00" });
  // What the page before was saving is shown here too, though it was read
  // before the hub had taken it.
  expect(screen.getByLabelText("Alerts an hour")).toHaveValue("8");
  expect(screen.getByLabelText("Digest time")).toHaveValue("10:00");
  expect(saveSentence("Alerts")).toBe("");
});

const UNANSWERED =
  "The hub did not answer, so the change may not be saved. Try again.";

function pass(ms: number) {
  return act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

test("a save the hub never answers gives way after 30 seconds, says so, and can be tried again", async () => {
  const saved = (own: Record<string, unknown>) => ({
    body: body({ settings: settings(own) }),
  });
  const fetched = await openPage(body(), {
    "PATCH /api/settings/notifications": [
      { hang: true },
      saved({ digest_time: "09:00" }),
      saved({ digest_time: "09:00", alerts_per_hour: 8 }),
    ],
  });
  const sent = () =>
    fetched.to("PATCH /api/settings/notifications").map((call) => call.body);
  vi.useFakeTimers();
  fill("Alerts an hour", "8");
  fill("Digest time", "09:00");
  press("Save");
  await pass(29_999);
  expect(sent()).toEqual([{ alerts_per_hour: 8 }]);
  expect(screen.queryByText(UNANSWERED)).toBeNull();
  await pass(1);
  const alerts = within(screen.getByRole("region", { name: "Alerts" }));
  expect(alerts.getByRole("alert")).toHaveTextContent(UNANSWERED);
  // The settings are read again before the next change goes.
  await pass(1);
  expect(sent()).toEqual([{ alerts_per_hour: 8 }, { digest_time: "09:00" }]);
  expect(screen.getByLabelText("Alerts an hour")).toHaveValue("8");
  expect(saveSentence()).toBe("Changes are not saved yet");
  press("Save");
  await pass(1);
  expect(sent()).toHaveLength(3);
  expect(sent()[2]).toEqual({ alerts_per_hour: 8 });
  expect(saveSentence("Alerts")).toBe("Saved.");
  expect(alerts.queryByRole("alert")).toBeNull();
});

test("a save the hub may have taken lets go of what was kept of it", async () => {
  await openPage([{ body: body() }, { hang: true }], {
    "PATCH /api/settings/notifications": { hang: true },
  });
  vi.useFakeTimers();
  fill("Alerts an hour", "8");
  press("Save");
  await pass(30_000);
  expect(kept("/api/settings/notifications")).toBeUndefined();
});

test("a save answered at 29 seconds is saved", async () => {
  const late = held({
    body: body({ settings: settings({ alerts_per_hour: 8 }) }),
  });
  const fetched = await openPage(body(), {
    "PATCH /api/settings/notifications": late.reply,
  });
  vi.useFakeTimers();
  fill("Alerts an hour", "8");
  press("Save");
  await pass(29_000);
  late.release();
  await pass(60_000);
  expect(saveSentence("Alerts")).toBe("Saved.");
  expect(screen.queryByText(UNANSWERED)).toBeNull();
  expect(fetched.to("PATCH /api/settings/notifications")).toHaveLength(1);
});

test("a page the hub does not answer again behind an earlier change says that it may be old", async () => {
  const before = held({});
  void inTurn(() => before.reply.after as Promise<unknown>);
  const fetched = await openPage([
    { body: body() },
    { hang: true },
    { body: body() },
  ]);
  const words = () => document.querySelector(".unsaved-place")?.textContent;
  expect(words()).toBe("Saving an earlier change…");
  vi.useFakeTimers();
  before.release();
  await act(() => vi.advanceTimersByTimeAsync(30_001).then(() => undefined));
  expect(words()).toContain(
    "The hub did not answer, so this page may be out of date.",
  );
  expect(fetched.to("GET /api/settings/notifications")).toHaveLength(2);
  press("Try again");
  await act(() => vi.advanceTimersByTimeAsync(1).then(() => undefined));
  expect(fetched.to("GET /api/settings/notifications")).toHaveLength(3);
  expect(words()).toBe("");
});

const PLACE = () => document.querySelector(".unsaved-place")?.textContent;
const MISSED = "The hub did not answer, so an earlier change may not be saved.";

function sentTo(fetched: Awaited<ReturnType<typeof openPage>>) {
  return fetched
    .to("PATCH /api/settings/notifications")
    .map((call) => call.body);
}

test("a save given up after its page was left is told on the page that is open", async () => {
  const fetched = await openPage(body(), {
    "PATCH /api/settings/notifications": [
      { hang: true },
      { body: body({ settings: settings({ digest_time: "09:00" }) }) },
    ],
  });
  vi.useFakeTimers();
  fill("Alerts an hour", "8");
  press("Save");
  cleanup();
  render(<App />);
  await pass(1);
  fill("Digest time", "09:00");
  press("Save");
  await pass(30_001);
  await pass(1);
  expect(sentTo(fetched)).toEqual([
    { alerts_per_hour: 8 },
    { digest_time: "09:00" },
  ]);
  expect(PLACE()).toContain(MISSED);
  press("Dismiss");
  expect(PLACE()).toBe("");
});

test.each([
  ["had taken", 8, [{ alerts_per_hour: 8 }, { alerts_per_hour: 5 }]],
  ["had not taken", 5, [{ alerts_per_hour: 8 }]],
])(
  "typed back after no answer, a setting is compared with what the hub %s",
  async (_, has, sent) => {
    const fetched = await openPage(
      [
        { body: body({ settings: settings({ alerts_per_hour: 5 }) }) },
        { body: body({ settings: settings({ alerts_per_hour: has }) }) },
      ],
      {
        "PATCH /api/settings/notifications": [
          { hang: true },
          { body: body({ settings: settings({ alerts_per_hour: 5 }) }) },
        ],
      },
    );
    vi.useFakeTimers();
    fill("Alerts an hour", "8");
    press("Save");
    await pass(30_001);
    fill("Alerts an hour", "5");
    const save = screen.queryByRole("button", { name: "Save" });
    expect(save === null).toBe(has === 5);
    if (save !== null) press("Save");
    await pass(1);
    expect(sentTo(fetched)).toEqual(sent);
    expect(PLACE()).toBe("");
    expect(screen.queryByText(UNANSWERED)).toBeNull();
  },
);

test("a change found to have been taken is no longer told as perhaps not saved", async () => {
  await openPage(
    [
      { body: body() },
      { body: body({ settings: settings({ alerts_per_hour: 8 }) }) },
    ],
    { "PATCH /api/settings/notifications": { hang: true } },
  );
  vi.useFakeTimers();
  fill("Alerts an hour", "8");
  press("Save");
  await pass(30_001);
  expect(screen.getByLabelText("Alerts an hour")).toHaveValue("8");
  expect(screen.queryByText(UNANSWERED)).toBeNull();
  expect(PLACE()).toBe("");
});

test("while what the hub has is not known, the old value can be saved and Discard says that it may be old", async () => {
  const was = body({ settings: settings({ alerts_per_hour: 5 }) });
  const fetched = await openPage(
    [{ body: was }, { hang: true }, { hang: true }, { body: was }],
    {
      "PATCH /api/settings/notifications": [{ hang: true }, { body: was }],
    },
  );
  vi.useFakeTimers();
  fill("Alerts an hour", "8");
  press("Save");
  await pass(60_001);
  expect(screen.getByText(UNANSWERED)).toBeInTheDocument();
  press("Discard");
  expect(screen.getByLabelText("Alerts an hour")).toHaveValue("5");
  await pass(30_001);
  expect(PLACE()).toContain(
    "The hub did not answer, so this page may be out of date.",
  );
  fill("Alerts an hour", "6");
  fill("Alerts an hour", "5");
  press("Save");
  await pass(1);
  expect(sentTo(fetched)).toEqual([
    { alerts_per_hour: 8 },
    { alerts_per_hour: 5 },
  ]);
  expect(saveSentence("Alerts")).toBe("Saved.");
});

test.each([
  ["never answered", { hang: true }],
  ["answered", { body: body({ settings: settings({ alerts_per_hour: 8 }) }) }],
])(
  "a value typed back while its save is on its way, then %s, is still to be saved",
  async (_, reply) => {
    const late = held(reply);
    const fetched = await openPage(
      [
        { body: body({ settings: settings({ alerts_per_hour: 5 }) }) },
        { body: body({ settings: settings({ alerts_per_hour: 8 }) }) },
      ],
      {
        "PATCH /api/settings/notifications": [
          "hang" in reply ? reply : late.reply,
          { body: body({ settings: settings({ alerts_per_hour: 5 }) }) },
        ],
      },
    );
    vi.useFakeTimers();
    fill("Alerts an hour", "8");
    press("Save");
    await pass(1);
    fill("Alerts an hour", "5");
    late.release();
    await pass(30_001);
    expect(screen.getByLabelText("Alerts an hour")).toHaveValue("5");
    press("Save");
    await pass(1);
    expect(sentTo(fetched)).toEqual([
      { alerts_per_hour: 8 },
      { alerts_per_hour: 5 },
    ]);
  },
);
