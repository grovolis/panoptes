import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import { authState, fill, healthy, press, stubApi } from "../test-helpers";

const account = {
  secret: "ABCDABCDABCDABCD",
  uri: "otpauth://totp/Panoptes:owner?issuer=Panoptes",
  qr: "data:image/png;base64,AAAA",
};
const recovery = {
  recovery_codes: ["aaaa-bbbb-cccc", "dddd-eeee-ffff", "gggg-hhhh-jjjj"],
  csrf: "token-signed-in",
};

const FILE = "format: 1\nhosts: []\n";
const SUMMARY = { hosts: 3, streams: 4, channels: 2, rules: 5, left_out: 0 };
const ADDRESS = "json://hooks.example.test/not-a-real-hook";
const HA_TOKEN = "test-ha-token-not-real";
const HEARTBEAT = "https://monitor.example.test/not-a-real-ping";

function need(overrides: Record<string, unknown>) {
  return {
    id: null,
    preset: null,
    channel_kind: null,
    turns_on: null,
    ...overrides,
  };
}

const NEEDS = [
  need({ kind: "model_key", name: "Anthropic", preset: "anthropic" }),
  need({
    kind: "channel",
    id: 4,
    name: "Chat",
    channel_kind: "apprise",
    turns_on: true,
  }),
  need({
    kind: "channel",
    id: 5,
    name: "Spare",
    channel_kind: "apprise",
    turns_on: false,
  }),
  need({
    kind: "home_assistant",
    id: 2,
    name: "House",
    turns_on: true,
    address: "https://ha.example.test:8123",
  }),
  need({ kind: "heartbeat", name: "Heartbeat" }),
  need({ kind: "host", id: 7, name: "nas" }),
];

const PRESETS = [
  {
    id: "anthropic",
    name: "Anthropic",
    adapter: "anthropic",
    base_url: "https://api.anthropic.com",
    auth: "x_api_key",
    key_required: true,
    triage_model: "small-model",
    digest_model: "large-model",
    capability: "json_schema",
    prices: {},
    local: false,
    tested: true,
  },
];

function resumed(extra: Parameters<typeof stubApi>[0] = {}) {
  return stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/settings/presets": { body: { presets: PRESETS } },
    ...extra,
  });
}

async function reachRestore(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = resumed(extra);
  render(<App />);
  await screen.findByRole("heading", { name: "How to set up" });
  press("Restore from a file");
  await screen.findByRole("heading", { name: "Restore from a file" });
  return fetched;
}

async function reachSecrets(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = await reachRestore({
    "POST /api/setup/restore/check": { body: { summary: SUMMARY } },
    "POST /api/setup/restore": { body: { summary: SUMMARY, needs: NEEDS } },
    "GET /api/setup/restore/needs": { body: { needs: NEEDS } },
    ...extra,
  });
  fill("Or paste it here", FILE);
  press("Check the file");
  await screen.findByText("3 hosts, 4 streams, 2 channels and 5 rules.");
  press("Restore");
  await screen.findByRole("heading", { name: "What still needs a secret" });
  return fetched;
}

function row(name: string): HTMLElement {
  return screen.getByRole("listitem", { name });
}

test("shows the choice after recovery codes", async () => {
  stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({ account: false, csrf: "token-start" }),
    "POST /api/setup/account": { body: account },
    "POST /api/setup/second-factor": { body: recovery },
  });
  render(<App />);
  await screen.findByRole("heading", { name: "Create the owner's account" });
  fill("Setup code", "abcde-fghjk");
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Repeat the password", "a long synthetic passphrase");
  press("Continue");
  await screen.findByRole("heading", { name: "Add a second factor" });
  fill("Code from your authenticator", "123456");
  press("Confirm");
  await screen.findByRole("heading", { name: "Save your recovery codes" });
  fireEvent.click(screen.getByLabelText("I have saved these codes"));
  press("Continue");
  expect(
    await screen.findByRole("heading", { name: "How to set up" }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Start from scratch" }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Restore from a file" }),
  ).toBeInTheDocument();
});

test("the restore branch counts its own steps", async () => {
  await reachRestore();
  const steps = screen.getByRole("list", { name: "Steps" });
  expect(
    within(steps)
      .getAllByRole("listitem")
      .map((item) => item.textContent),
  ).toEqual([
    "Your account (done)",
    "Second factor (done)",
    "Recovery codes (done)",
    "4Restore",
    "5Secrets",
  ]);
  expect(screen.getByText("Step 4 of 5: Restore")).toBeInTheDocument();
});

test("checks a pasted file and shows the summary", async () => {
  const fetched = await reachRestore({
    "POST /api/setup/restore/check": {
      body: { summary: { ...SUMMARY, left_out: 2 } },
    },
  });
  expect(screen.queryByRole("button", { name: "Restore" })).toBeNull();
  fill("Or paste it here", FILE);
  press("Check the file");
  expect(
    await screen.findByText("3 hosts, 4 streams, 2 channels and 5 rules."),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "1 host's streams and rules will be left out because this hub does not watch its own Docker.",
    ),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/setup/restore/check")[0]?.body).toEqual({
    text: FILE,
  });
  expect(screen.getByRole("button", { name: "Restore" })).toBeInTheDocument();
  expect(fetched.to("POST /api/setup/restore")).toHaveLength(0);
});

test("the check names every address the file sets", async () => {
  await reachRestore({
    "POST /api/setup/restore/check": {
      body: {
        summary: {
          ...SUMMARY,
          addresses: [
            { what: "Triage model", address: "https://llm.example.test" },
            {
              what: "Links in notifications",
              address: "https://hub.example.test",
            },
          ],
        },
      },
    },
  });
  fill("Or paste it here", FILE);
  press("Check the file");
  await screen.findByText("3 hosts, 4 streams, 2 channels and 5 rules.");
  expect(
    screen.getByText(/The file sets these addresses\. Restore it only if each/),
  ).toBeInTheDocument();
  const listed = within(
    screen.getByRole("list", { name: "Addresses in the file" }),
  )
    .getAllByRole("listitem")
    .map((item) => item.textContent);
  expect(listed).toEqual([
    "Triage model: https://llm.example.test",
    "Links in notifications: https://hub.example.test",
  ]);
});

test("a summary of one of each is in the singular, and nothing is left out", async () => {
  await reachRestore({
    "POST /api/setup/restore/check": {
      body: {
        summary: { hosts: 1, streams: 1, channels: 1, rules: 1, left_out: 0 },
      },
    },
  });
  fill("Or paste it here", FILE);
  press("Check the file");
  expect(
    await screen.findByText("1 host, 1 stream, 1 channel and 1 rule."),
  ).toBeInTheDocument();
  expect(screen.queryByText(/will be left out/)).toBeNull();
});

test("shows each problem with its place", async () => {
  await reachRestore({
    "POST /api/setup/restore/check": {
      status: 422,
      body: {
        problems: [
          { place: "hosts[2].port", sentence: "The port is 1 to 65535." },
          { place: "channels[0].name", sentence: "<b>Name it.</b>" },
        ],
      },
    },
  });
  fill("Or paste it here", FILE);
  press("Check the file");
  const first = await screen.findByText(/^hosts\[2\]\.port/);
  expect(first.closest("li")).toHaveTextContent(
    "hosts[2].port: The port is 1 to 65535.",
  );
  expect(
    screen.getByText(/^channels\[0\]\.name/).closest("li"),
  ).toHaveTextContent("channels[0].name: <b>Name it.</b>");
  expect(document.querySelector(".setup-main b")).toBeNull();
  expect(screen.queryByRole("button", { name: "Restore" })).toBeNull();
});

test("a changed file must be checked again before it is restored", async () => {
  await reachRestore({
    "POST /api/setup/restore/check": { body: { summary: SUMMARY } },
  });
  fill("Or paste it here", FILE);
  press("Check the file");
  await screen.findByRole("button", { name: "Restore" });
  fill("Or paste it here", `${FILE}# changed\n`);
  expect(screen.queryByRole("button", { name: "Restore" })).toBeNull();
  expect(
    screen.queryByText("3 hosts, 4 streams, 2 channels and 5 rules."),
  ).toBeNull();
});

test("upload reads the chosen file", async () => {
  const fetched = await reachRestore({
    "POST /api/setup/restore/check": { body: { summary: SUMMARY } },
  });
  const input = screen.getByLabelText("Choose the file");
  expect(input).toHaveAttribute("type", "file");
  expect(input).toHaveAttribute("accept", ".yaml,.yml");
  const file = new File([FILE], "panoptes-config.yaml", {
    type: "application/yaml",
  });
  fireEvent.change(input, { target: { files: [file] } });
  await waitFor(() => {
    expect(screen.getByLabelText("Or paste it here")).toHaveValue(FILE);
  });
  press("Check the file");
  await screen.findByText("3 hosts, 4 streams, 2 channels and 5 rules.");
  expect(fetched.to("POST /api/setup/restore/check")[0]?.body).toEqual({
    text: FILE,
  });
});

test("restores and shows the needs", async () => {
  const fetched = await reachSecrets();
  expect(fetched.to("POST /api/setup/restore")[0]?.body).toEqual({
    text: FILE,
  });
  expect(screen.getByText("Step 5 of 5: Secrets")).toBeInTheDocument();
  expect(await within(row("Anthropic")).findByLabelText("Key")).toHaveAttribute(
    "type",
    "password",
  );
  expect(within(row("Chat")).getByLabelText("Apprise URL")).toHaveAttribute(
    "type",
    "password",
  );
  expect(within(row("House")).getByLabelText("Token")).toHaveAttribute(
    "type",
    "password",
  );
  // The file chose where the token goes, so the owner sees it before typing.
  expect(row("House")).toHaveTextContent(
    "Sent to https://ha.example.test:8123",
  );
  // The heartbeat is named as its page names it, and not twice.
  expect(row("Heartbeat")).not.toHaveTextContent("Outside monitor");
  expect(within(row("Heartbeat")).getAllByText("Heartbeat")).toHaveLength(1);
  expect(
    screen.getByText(
      "The file holds no password, key or token, but it does hold addresses. Check where each secret goes, then type it again here, or later on its page.",
    ),
  ).toBeInTheDocument();
  expect(
    within(row("Heartbeat")).getByLabelText("Heartbeat address"),
  ).toHaveAttribute("type", "password");
  expect(row("nas")).toHaveTextContent(
    "Waiting for pairing. Pair it on the Hosts page once its agent runs the new snippet.",
  );
  expect(within(row("nas")).queryByRole("textbox")).toBeNull();
  expect(screen.getByText(/stays off/)).toBeInTheDocument();
});

test("saves a channel address through its route and says it is on again", async () => {
  const fetched = await reachSecrets({
    "PUT /api/settings/notifications/channels/4/address": { status: 204 },
    "PUT /api/settings/notifications/channels/5/address": { status: 204 },
  });
  fireEvent.input(within(row("Chat")).getByLabelText("Apprise URL"), {
    target: { value: ADDRESS },
  });
  fireEvent.click(within(row("Chat")).getByRole("button", { name: "Save" }));
  expect(
    await within(row("Chat")).findByText("Saved. It is on again."),
  ).toBeInTheDocument();
  expect(
    fetched.to("PUT /api/settings/notifications/channels/4/address")[0]?.body,
  ).toEqual({ url: ADDRESS });
  expect(within(row("Chat")).queryByLabelText("Apprise URL")).toBeNull();

  fireEvent.input(within(row("Spare")).getByLabelText("Apprise URL"), {
    target: { value: ADDRESS },
  });
  fireEvent.click(within(row("Spare")).getByRole("button", { name: "Save" }));
  expect(
    await within(row("Spare")).findByText("Saved. It stays off, as it was."),
  ).toBeInTheDocument();
});

test("the token, the heartbeat and the key go to their own routes", async () => {
  const fetched = await reachSecrets({
    "PUT /api/sources/2/token": { body: { token_set: true } },
    "PUT /api/settings/heartbeat": {
      body: { url_set: true, last_ms: null, ok: null, problem: null },
    },
    "PUT /api/settings/model/keys/anthropic": { body: { key_set: true } },
  });
  fireEvent.input(within(row("House")).getByLabelText("Token"), {
    target: { value: HA_TOKEN },
  });
  fireEvent.click(within(row("House")).getByRole("button", { name: "Save" }));
  expect(
    await within(row("House")).findByText("Saved. It is on again."),
  ).toBeInTheDocument();
  expect(fetched.to("PUT /api/sources/2/token")[0]?.body).toEqual({
    token: HA_TOKEN,
  });

  fireEvent.input(
    within(row("Heartbeat")).getByLabelText("Heartbeat address"),
    {
      target: { value: HEARTBEAT },
    },
  );
  fireEvent.click(
    within(row("Heartbeat")).getByRole("button", { name: "Save" }),
  );
  await within(row("Heartbeat")).findByText("Saved. It is on again.");
  expect(fetched.to("PUT /api/settings/heartbeat")[0]?.body).toEqual({
    url: HEARTBEAT,
  });

  fireEvent.input(await within(row("Anthropic")).findByLabelText("Key"), {
    target: { value: "test-key-not-real" },
  });
  fireEvent.click(
    within(row("Anthropic")).getByRole("button", { name: "Save key" }),
  );
  await within(row("Anthropic")).findByText("Saved. It is on again.");
  expect(fetched.to("PUT /api/settings/model/keys/anthropic")[0]?.body).toEqual(
    { key: "test-key-not-real" },
  );
});

test("a secret field is empty after saving", async () => {
  await reachSecrets({
    "PUT /api/sources/2/token": {
      status: 422,
      body: { detail: "The token was refused." },
    },
  });
  const field = within(row("House")).getByLabelText("Token");
  fireEvent.input(field, { target: { value: HA_TOKEN } });
  fireEvent.click(within(row("House")).getByRole("button", { name: "Save" }));
  expect(
    await within(row("House")).findByText("The token was refused."),
  ).toBeInTheDocument();
  expect(within(row("House")).getByLabelText("Token")).toHaveValue("");
  for (const input of document.querySelectorAll("input")) {
    expect(input.value).not.toBe(HA_TOKEN);
  }
  expect(document.body.innerHTML).not.toContain(HA_TOKEN);
});

test("finish calls the finish route", async () => {
  const fetched = await reachSecrets({
    "POST /api/setup/finish": { status: 204 },
  });
  press("Finish setup");
  await waitFor(() => {
    expect(fetched.to("POST /api/setup/finish")).toHaveLength(1);
  });
});

test("a hub already restored goes on to what still needs a secret", async () => {
  const fetched = await reachRestore({
    "POST /api/setup/restore/check": {
      status: 409,
      body: {
        detail:
          "This hub is already set up. A configuration can only be restored into a new hub.",
      },
    },
    "GET /api/setup/restore/needs": { body: { needs: NEEDS } },
  });
  press("Check the file");
  expect(
    await screen.findByRole("heading", { name: "What still needs a secret" }),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "This hub is already set up. A configuration can only be restored into a new hub.",
    ),
  ).toBeInTheDocument();
  expect(
    await screen.findByRole("listitem", { name: "Chat" }),
  ).toBeInTheDocument();
  expect(fetched.to("GET /api/setup/restore/needs")).toHaveLength(1);
});

test("reached because the hub is not fresh, the secrets step offers a way back", async () => {
  await reachRestore({
    "POST /api/setup/restore/check": {
      status: 409,
      body: {
        detail:
          "This hub is already set up. A configuration can only be restored into a new hub.",
      },
    },
    "GET /api/setup/restore/needs": { body: { needs: [] } },
  });
  press("Check the file");
  await screen.findByRole("heading", { name: "What still needs a secret" });
  press("Back");
  expect(
    await screen.findByRole("heading", { name: "How to set up" }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Start from scratch" }),
  ).toBeInTheDocument();
});

test("after a restore, the secrets step has no way back", async () => {
  await reachSecrets();
  expect(screen.queryByRole("button", { name: "Back" })).toBeNull();
});

test("start from scratch goes on to the Docker host", async () => {
  resumed({
    "GET /api/setup/docker": {
      body: {
        configured: true,
        name: "test-host",
        watching: true,
        reachable: true,
        containers: 3,
        error: null,
      },
    },
  });
  render(<App />);
  await screen.findByRole("heading", { name: "How to set up" });
  press("Start from scratch");
  expect(
    await screen.findByRole("heading", { name: "Confirm the Docker host" }),
  ).toBeInTheDocument();
  expect(screen.getByText("Step 4 of 8: Docker host")).toBeInTheDocument();
});
