import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { App } from "../app";
import { firstReadSpend } from "./wizard";
import css from "../style.css?raw";
import {
  authState,
  deletedClassesIn,
  fill,
  healthy,
  press,
  ruleFor,
  stubApi,
} from "../test-helpers";

const account = {
  secret: "ABCDABCDABCDABCD",
  uri: "otpauth://totp/Panoptes:owner?issuer=Panoptes",
  qr: "data:image/png;base64,AAAA",
};
const recovery = {
  recovery_codes: ["aaaa-bbbb-cccc", "dddd-eeee-ffff", "gggg-hhhh-jjjj"],
  csrf: "token-signed-in",
};
const docker = {
  configured: true,
  name: "test-host",
  watching: true,
  reachable: true,
  containers: 3,
  error: null,
};

const KEY = "test-key-not-real";
const PASSWORD = "not-a-real-password";
const USER_KEY = "test-user-not-real";
const APP_TOKEN = "test-token-not-real";

const NOTIFICATIONS = "/api/settings/notifications";

function channel(overrides: Record<string, unknown> = {}) {
  return {
    id: 1,
    name: "Phone",
    kind: "pushover",
    alerts: true,
    digest: true,
    notices: true,
    enabled: true,
    address_set: true,
    ...overrides,
  };
}

function notifications(channels: unknown[] = []) {
  return {
    settings: {
      base_url: null,
      alerts_per_hour: 4,
      cool_down_minutes: 30,
      digest_time: "08:00",
      digest_timezone: "",
      all_clear: true,
    },
    channels,
    dry_run: false,
  };
}

function preset(overrides: Record<string, unknown>) {
  return {
    adapter: "openai",
    base_url: "https://api.example.org/v1",
    auth: "bearer",
    key_required: true,
    triage_model: null,
    digest_model: null,
    capability: "json_schema",
    prices: {},
    local: false,
    tested: false,
    ...overrides,
  };
}

const presets = [
  preset({
    id: "anthropic",
    name: "Anthropic",
    adapter: "anthropic",
    base_url: "https://api.anthropic.com",
    auth: "x_api_key",
    triage_model: "small-model",
    digest_model: "large-model",
    tested: true,
  }),
  preset({
    id: "ollama",
    name: "Ollama",
    base_url: "http://localhost:11434/v1",
    auth: "none",
    key_required: false,
    local: true,
    tested: true,
  }),
  preset({
    id: "custom",
    name: "Custom",
    base_url: null,
    key_required: false,
    capability: "prompt_only",
  }),
  preset({
    id: "router",
    name: "Router",
    key_required: false,
    digest_model: "router-digest-model",
  }),
];

function job(overrides: Record<string, unknown> = {}) {
  return {
    preset: null,
    model: null,
    base_url: null,
    capability: null,
    price: null,
    key_set: false,
    ...overrides,
  };
}

function model(overrides: Record<string, unknown> = {}) {
  return {
    triage: job(),
    digest: job(),
    privacy: "standard",
    about_setup: "",
    dry_run: false,
    keep_request_bodies: false,
    timeout_seconds: 60,
    monthly_cap_usd: null,
    monthly_token_cap: null,
    ...overrides,
  };
}

const pipeline = {
  values: { interval_seconds: 300, min_level: 30 },
  defaults: { interval_seconds: 300, min_level: 30 },
  bounds: { interval_seconds: [30, 86400], min_level: [10, 50] },
  after_restart: [],
};

const preview = {
  window_hours: 24,
  recorded: { runs: 0, triaged: 0, cost_usd: "0", cost_known: true },
  current: { groups: 0, requests: 0, cost_usd: null },
  presets: {
    frugal: { groups: 3, requests: 2, cost_usd: null },
    balanced: { groups: 6, requests: 4, cost_usd: null },
    thorough: { groups: 12, requests: 6, cost_usd: null },
  },
  cost_unknown: "no_provider",
};

// A wizard resumed, or past its recovery codes, asks how to set up first.
async function chooseScratch() {
  await screen.findByRole("heading", { name: "How to set up" });
  press("Start from scratch");
}

async function reachModel(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": { body: docker },
    "GET /api/sources": { body: { sources: [] } },
    "POST /api/setup/home-assistant/skip": { status: 204 },
    "GET /api/settings/presets": { body: { presets } },
    "GET /api/settings/model": { body: model() },
    "GET /api/settings/volume": { body: { preset: "balanced" } },
    "GET /api/settings/pipeline": { body: pipeline },
    "GET /api/settings/volume/preview": { body: preview },
    ...extra,
  });
  render(<App />);
  await chooseScratch();
  await screen.findByRole("heading", { name: "Confirm the Docker host" });
  press("Continue");
  await screen.findByRole("heading", { name: "Add Home Assistant" });
  press("Skip for now");
  await screen.findByRole("heading", { name: "Choose privacy" });
  await screen.findByRole("radio", { name: "Strict" });
  press("Continue");
  await screen.findByRole("heading", { name: "Choose a model provider" });
  await screen.findByLabelText("Provider");
  return fetched;
}

async function reachPrivacy(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": { body: docker },
    "GET /api/sources": { body: { sources: [] } },
    "POST /api/setup/home-assistant/skip": { status: 204 },
    "GET /api/settings/presets": { body: { presets } },
    "GET /api/settings/model": { body: model() },
    "GET /api/settings/volume": { body: { preset: "balanced" } },
    "GET /api/settings/pipeline": { body: pipeline },
    "GET /api/settings/volume/preview": { body: preview },
    ...extra,
  });
  render(<App />);
  await chooseScratch();
  await screen.findByRole("heading", { name: "Confirm the Docker host" });
  press("Continue");
  await screen.findByRole("heading", { name: "Add Home Assistant" });
  press("Skip for now");
  await screen.findByRole("heading", { name: "Choose privacy" });
  await screen.findByRole("radio", { name: "Strict" });
  return fetched;
}

function chooseProvider(id: string) {
  fireEvent.change(screen.getByLabelText("Provider"), {
    target: { value: id },
  });
}

async function reachSecondFactor(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({ account: false, csrf: "token-start" }),
    "POST /api/setup/account": { body: account },
    "POST /api/setup/second-factor": { body: recovery },
    ...extra,
  });
  render(<App />);
  await screen.findByRole("heading", { name: "Create the owner's account" });
  fill("Setup code", "abcde-fghjk");
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Repeat the password", "a long synthetic passphrase");
  press("Continue");
  await screen.findByRole("heading", { name: "Add a second factor" });
  return fetched;
}

async function reachRecoveryCodes(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = await reachSecondFactor(extra);
  fill("Code from your authenticator", "123456");
  press("Confirm");
  await screen.findByRole("heading", { name: "Save your recovery codes" });
  return fetched;
}

test("first start shows the wizard and sends the setup code", async () => {
  const fetched = await reachSecondFactor();
  const [call] = fetched.to("POST /api/setup/account");
  expect(call?.body).toEqual({
    setup_code: "abcde-fghjk",
    username: "owner",
    password: "a long synthetic passphrase",
  });
  expect(call?.headers.get("X-CSRF-Token")).toBe("token-start");
});

test("the first step asks for the right things and shows the server's refusal", async () => {
  stubApi({
    "GET /api/auth/state": authState({ account: false }),
    "POST /api/setup/account": {
      status: 403,
      body: {
        detail:
          "That setup code is not right. The hub prints it in its log when it starts.",
      },
    },
  });
  render(<App />);
  await screen.findByRole("heading", { name: "Create the owner's account" });
  expect(screen.getByLabelText("User name")).toHaveAttribute(
    "autocomplete",
    "username",
  );
  expect(screen.getByLabelText("Password")).toHaveAttribute(
    "autocomplete",
    "new-password",
  );
  expect(screen.getByLabelText("Password")).toHaveAttribute("type", "password");
  expect(screen.getByText(/12 to 256 characters/)).toBeInTheDocument();
  fill("Setup code", "wrong");
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Repeat the password", "a long synthetic passphrase");
  press("Continue");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "That setup code is not right. The hub prints it in its log when it starts.",
  );
  expect(
    screen.queryByRole("heading", { name: "Add a second factor" }),
  ).not.toBeInTheDocument();
});

test("two passwords that differ are refused before anything is sent", async () => {
  const fetched = stubApi({
    "GET /api/auth/state": authState({ account: false }),
    "POST /api/setup/account": { body: account },
  });
  render(<App />);
  await screen.findByRole("heading", { name: "Create the owner's account" });
  expect(screen.getByLabelText("Repeat the password")).toHaveAttribute(
    "type",
    "password",
  );
  expect(screen.getByLabelText("Repeat the password")).toHaveAttribute(
    "autocomplete",
    "new-password",
  );
  fill("Setup code", "abcde-fghjk");
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Repeat the password", "a long synthetic passphrase!");
  press("Continue");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The two passwords differ.",
  );
  expect(fetched.to("POST /api/setup/account")).toHaveLength(0);
});

test("the second factor step offers the authenticator link on this device", async () => {
  await reachSecondFactor();
  const link = screen.getByRole("link", {
    name: "Open in an authenticator app on this device",
  });
  expect(link).toHaveAttribute("href", account.uri);
});

test("a URI that is not an otpauth one is not offered as a link", async () => {
  await reachSecondFactor({
    "POST /api/setup/account": {
      body: { ...account, uri: "javascript:alert(1)" },
    },
  });
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
});

test("the second factor step shows the QR code as an image and the secret as text", async () => {
  await reachSecondFactor();
  const image = screen.getByRole("img", {
    name: "QR code for your authenticator app",
  });
  expect(image).toHaveAttribute("src", account.qr);
  const secret = screen.getByText(account.secret);
  expect(secret.tagName).toBe("CODE");
  const field = screen.getByLabelText("Code from your authenticator");
  expect(field).toHaveAttribute("inputmode", "numeric");
  expect(field).toHaveAttribute("autocomplete", "one-time-code");

  const write = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText: write } });
  press("Copy secret");
  expect(write).toHaveBeenCalledWith(account.secret);
  expect(await screen.findByText("Copied")).toBeInTheDocument();
});

test("a wrong code stays on the step and a lapsed setup starts again", async () => {
  stubApi({
    "GET /api/auth/state": authState({ account: false }),
    "POST /api/setup/account": { body: account },
    "POST /api/setup/second-factor": [
      { status: 422, body: { detail: "That code is not right." } },
      { status: 410, body: { detail: "This setup has expired. Start again." } },
    ],
  });
  render(<App />);
  await screen.findByRole("heading", { name: "Create the owner's account" });
  fill("Setup code", "abcde-fghjk");
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Repeat the password", "a long synthetic passphrase");
  press("Continue");
  await screen.findByRole("heading", { name: "Add a second factor" });
  fill("Code from your authenticator", "000000");
  press("Confirm");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "That code is not right.",
  );
  fill("Code from your authenticator", "000001");
  press("Confirm");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "This setup has expired. Start again.",
  );
  press("Start again");
  expect(
    await screen.findByRole("heading", { name: "Create the owner's account" }),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("Password")).toHaveValue("");
});

test("continue after recovery codes needs the checkbox", async () => {
  await reachRecoveryCodes({
    "GET /api/setup/docker": { body: docker },
  });
  for (const code of recovery.recovery_codes) {
    expect(screen.getByText(code)).toBeInTheDocument();
  }
  const next = screen.getByRole("button", { name: "Continue" });
  expect(next).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(next);
  expect(
    screen.getByRole("heading", { name: "Save your recovery codes" }),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByLabelText("I have saved these codes"));
  expect(next).not.toHaveAttribute("aria-disabled");
  fireEvent.click(next);
  await chooseScratch();
  expect(
    await screen.findByRole("heading", { name: "Confirm the Docker host" }),
  ).toBeInTheDocument();
});

test("the recovery codes can be copied and downloaded as text", async () => {
  await reachRecoveryCodes();
  const write = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText: write } });
  press("Copy codes");
  expect(write).toHaveBeenCalledWith(recovery.recovery_codes.join("\n"));

  const made: Blob[] = [];
  URL.createObjectURL = vi.fn((blob: Blob) => {
    made.push(blob);
    return "blob:test";
  });
  const revoke = vi.fn();
  URL.revokeObjectURL = revoke;
  const click = vi
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(() => undefined);
  vi.useFakeTimers();
  try {
    press("Download as text");
    expect(click).toHaveBeenCalledOnce();
    // Revoked at once, Safari can cancel the download it has only just begun.
    expect(revoke).not.toHaveBeenCalled();
    vi.advanceTimersByTime(60_000);
    expect(revoke).toHaveBeenCalledWith("blob:test");
  } finally {
    vi.useRealTimers();
  }
  expect(await made[0]?.text()).toContain("aaaa-bbbb-cccc");
});

test("docker step shows the unreachable sentence and can check again", async () => {
  stubApi({
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": [
      {
        body: {
          ...docker,
          reachable: false,
          error: "Docker did not answer within five seconds.",
        },
      },
      { body: docker },
    ],
  });
  render(<App />);
  await chooseScratch();
  expect(
    await screen.findByRole("heading", { name: "Confirm the Docker host" }),
  ).toBeInTheDocument();
  expect(
    await screen.findByText("Docker did not answer within five seconds."),
  ).toBeInTheDocument();
  expect(screen.getByText("Not reachable")).toBeInTheDocument();
  press("Check again");
  expect(await screen.findByText("Reachable")).toBeInTheDocument();
  expect(
    screen.queryByText("Docker did not answer within five seconds."),
  ).not.toBeInTheDocument();
  expect(screen.getByText("3")).toBeInTheDocument();
  expect(screen.getByText("test-host")).toBeInTheDocument();
});

test("the owner chooses whether to watch the Docker host, then goes on", async () => {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": { body: docker },
    "POST /api/setup/docker": { body: { ...docker, watching: false } },
    "GET /api/sources": { body: { sources: [] } },
    "POST /api/setup/home-assistant/skip": { status: 204 },
    "GET /api/settings/presets": { body: { presets } },
    "GET /api/settings/model": { body: model() },
  });
  render(<App />);
  await chooseScratch();
  await screen.findByRole("heading", { name: "Confirm the Docker host" });
  await screen.findByText("Reachable");
  const watch = screen.getByRole("radio", { name: "Watch this Docker host" });
  const leave = screen.getByRole("radio", { name: "Don't watch it" });
  expect(watch).toBeChecked();
  expect(leave).toHaveAccessibleDescription("Panoptes leaves it alone.");
  fireEvent.click(leave);
  await vi.waitFor(() => {
    expect(leave).toBeChecked();
  });
  expect(fetched.to("POST /api/setup/docker")[0]?.body).toEqual({
    watch: false,
  });
  fireEvent.click(watch);
  expect(fetched.to("POST /api/setup/docker")[1]?.body).toEqual({
    watch: true,
  });
  press("Continue");
  await screen.findByRole("heading", { name: "Add Home Assistant" });
  press("Skip for now");
  expect(
    await screen.findByRole("heading", { name: "Choose privacy" }),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/setup/finish")).toHaveLength(0);
});

test("with no local Docker host the step says so and lets the owner go on", async () => {
  stubApi({
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": {
      body: {
        configured: false,
        name: null,
        watching: false,
        reachable: null,
        containers: 0,
        error: null,
      },
    },
  });
  render(<App />);
  await chooseScratch();
  await screen.findByRole("heading", { name: "Confirm the Docker host" });
  expect(
    await screen.findByText(/There is no local Docker host to watch/),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("radio", { name: "Watch this Docker host" }),
  ).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Continue" })).not.toHaveAttribute(
    "aria-disabled",
  );
});

test("the Home Assistant form keeps to a field's width inside its step", () => {
  expect(css.replace(/\s+/g, " ")).toMatch(
    /\.wiz-step \.hs-form \{ max-width: 480px; \}/,
  );
});

test("lists every step, Home Assistant among them, and nothing as later", async () => {
  stubApi({
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": { body: docker },
  });
  render(<App />);
  await chooseScratch();
  await screen.findByRole("heading", { name: "Confirm the Docker host" });
  const steps = screen.getByRole("list", { name: "Steps" });
  expect(
    within(steps)
      .getAllByRole("listitem")
      .map((item) => item.textContent),
  ).toEqual([
    "Your account (done)",
    "Second factor (done)",
    "Recovery codes (done)",
    "4Docker host",
    "5Home Assistant",
    "6Privacy",
    "7Model provider",
    "8Volume",
    "9Notifications",
  ]);
  expect(within(steps).getAllByRole("listitem")[3]).toHaveAttribute(
    "aria-current",
    "step",
  );
  expect(screen.queryByText("In a later version")).toBeNull();
  expect(screen.getByText("Step 4 of 9: Docker host")).toBeInTheDocument();
});

test("text from the API is rendered as text", async () => {
  stubApi({
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": {
      body: {
        ...docker,
        name: "<img src=x onerror=alert(1)>",
        reachable: false,
        error: "<b>refused</b>",
      },
    },
  });
  const { container } = render(<App />);
  await chooseScratch();
  expect(
    await screen.findByText("<img src=x onerror=alert(1)>"),
  ).toBeInTheDocument();
  expect(screen.getByText("<b>refused</b>")).toBeInTheDocument();
  expect(container.querySelector("img")).toBeNull();
  for (const bold of container.querySelectorAll("b")) {
    expect(bold.textContent).not.toBe("refused");
  }
});

test("the wizard resumed at the choice points to new recovery codes", async () => {
  stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": { body: docker },
  });
  render(<App />);
  await screen.findByRole("heading", { name: "How to set up" });
  expect(
    screen.getByText(
      /If you did not save your recovery codes, make new ones in/,
    ),
  ).toHaveTextContent(
    "If you did not save your recovery codes, make new ones in Account and security.",
  );
  fireEvent.click(screen.getByRole("link", { name: "Account and security" }));
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: "Account and security",
    }),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("Password")).toBeInTheDocument();
  expect(
    screen.queryByRole("navigation", { name: "Main" }),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", { name: "Back to setup" }));
  expect(
    await screen.findByRole("heading", { name: "How to set up" }),
  ).toBeInTheDocument();
  press("Start from scratch");
  await screen.findByRole("heading", { name: "Confirm the Docker host" });
  expect(
    screen.queryByText(/If you did not save your recovery codes/),
  ).not.toBeInTheDocument();
});

test("the wizard reached step by step does not point to new recovery codes", async () => {
  await reachRecoveryCodes({ "GET /api/setup/docker": { body: docker } });
  fireEvent.click(screen.getByLabelText("I have saved these codes"));
  press("Continue");
  await screen.findByRole("heading", { name: "How to set up" });
  expect(
    screen.queryByText(/If you did not save your recovery codes/),
  ).not.toBeInTheDocument();
});

const HA_URL = "http://ha.example.org:8123";
const HA_TOKEN = "test-ha-token-not-real";

function homeAssistant(overrides: Record<string, unknown> = {}) {
  return {
    id: 2,
    kind: "home_assistant",
    name: "Home Assistant",
    enabled: true,
    url: HA_URL,
    token_set: true,
    state: "not_read",
    error: null,
    first_read_ms: 0,
    ...overrides,
  };
}

async function reachHomeAssistant(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": { body: docker },
    "GET /api/sources": { body: { sources: [] } },
    "POST /api/setup/home-assistant/skip": { status: 204 },
    "GET /api/settings/presets": { body: { presets } },
    "GET /api/settings/model": { body: model() },
    ...extra,
  });
  render(<App />);
  await chooseScratch();
  await screen.findByRole("heading", { name: "Confirm the Docker host" });
  press("Continue");
  await screen.findByRole("heading", { name: "Add Home Assistant" });
  return fetched;
}

test("the Home Assistant step tests, adds and goes on", async () => {
  const fetched = await reachHomeAssistant({
    "POST /api/sources/home-assistant/test": {
      body: { outcome: "passed", part: null, sentence: null },
    },
    "POST /api/setup/home-assistant": { status: 201, body: homeAssistant() },
  });
  await screen.findByLabelText("Address");
  expect(screen.getByText("Step 5 of 9: Home Assistant")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Skip for now" })).toBeVisible();
  fill("Address", HA_URL);
  const token = screen.getByLabelText("Access token");
  expect(token).toHaveAttribute("type", "password");
  fireEvent.input(token, { target: { value: HA_TOKEN } });
  press("Test");
  expect(await screen.findByText(/The connection works/)).toBeInTheDocument();
  expect(fetched.to("POST /api/sources/home-assistant/test")[0]?.body).toEqual({
    url: HA_URL,
    token: HA_TOKEN,
  });
  press("Add Home Assistant");
  expect(await screen.findByText("Home Assistant is added.")).toBeVisible();
  expect(fetched.to("POST /api/setup/home-assistant")[0]?.body).toEqual({
    url: HA_URL,
    token: HA_TOKEN,
  });
  expect(fetched.to("POST /api/sources/home-assistant")).toHaveLength(0);
  // One instance in the wizard: the form gives way to what was added.
  expect(screen.queryByLabelText("Access token")).toBeNull();
  expect(screen.queryByRole("button", { name: "Skip for now" })).toBeNull();
  expect(document.body.innerHTML).not.toContain(HA_TOKEN);
  press("Continue");
  expect(
    await screen.findByRole("heading", { name: "Choose privacy" }),
  ).toBeInTheDocument();
});

test("the wizard has no network field", async () => {
  await reachHomeAssistant();
  const form = await screen.findByRole("form", { name: "Add Home Assistant" });
  expect(within(form).getByLabelText("Address")).toBeInTheDocument();
  expect(within(form).queryByLabelText("Network")).toBeNull();
  expect(document.querySelector("datalist")).toBeNull();
});

test("the Home Assistant step is skipped through its route, and goes on", async () => {
  const fetched = await reachHomeAssistant();
  press("Skip for now");
  expect(
    await screen.findByRole("heading", { name: "Choose privacy" }),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/setup/home-assistant/skip")).toHaveLength(1);
  expect(fetched.to("POST /api/setup/home-assistant")).toHaveLength(0);
  expect(fetched.to("POST /api/sources/home-assistant")).toHaveLength(0);
});

test("a refused skip shows its sentence and stays on the step", async () => {
  await reachHomeAssistant({
    "POST /api/setup/home-assistant/skip": {
      status: 500,
      body: { detail: "The hub could not skip the step." },
    },
  });
  press("Skip for now");
  expect(
    await screen.findByText("The hub could not skip the step."),
  ).toBeVisible();
  expect(
    screen.getByRole("heading", { name: "Add Home Assistant" }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("heading", { name: "Choose a model provider" }),
  ).toBeNull();
});

test("a refused Home Assistant add shows the hub's sentence and keeps the step", async () => {
  await reachHomeAssistant({
    "POST /api/setup/home-assistant": {
      status: 422,
      body: { detail: "Home Assistant refused the token.", part: "config" },
    },
  });
  await screen.findByLabelText("Address");
  fill("Address", HA_URL);
  const token = screen.getByLabelText("Access token");
  fireEvent.input(token, { target: { value: HA_TOKEN } });
  press("Add Home Assistant");
  expect(
    await screen.findByText("Home Assistant refused the token."),
  ).toBeVisible();
  expect(token).toHaveValue("");
  expect(screen.getByRole("button", { name: "Skip for now" })).toBeVisible();
});

test("a Home Assistant already added shows as added and goes on", async () => {
  await reachHomeAssistant({
    "GET /api/sources": {
      body: { sources: [homeAssistant({ name: "Cabin" })] },
    },
  });
  expect(await screen.findByText("Cabin is added.")).toBeVisible();
  expect(screen.queryByLabelText("Access token")).toBeNull();
  press("Continue");
  expect(
    await screen.findByRole("heading", { name: "Choose privacy" }),
  ).toBeInTheDocument();
});

test("goes from Docker to the model step", async () => {
  await reachModel();
  expect(
    screen.getByText(
      "Panoptes sends what is left after its filters to this model to decide what matters. You can change it later in Settings.",
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "Without a model, hard rules still alert and every issue is listed.",
    ),
  ).toBeInTheDocument();
  // Compact: the provider alone, no model, capability or price.
  expect(screen.queryByLabelText("Model")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Capability")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Input")).not.toBeInTheDocument();
  const steps = screen.getByRole("list", { name: "Steps" });
  expect(within(steps).getAllByRole("listitem")[6]).toHaveAttribute(
    "aria-current",
    "step",
  );
});

test("sets one provider for both jobs and a key", async () => {
  const fetched = await reachModel({
    "PUT /api/settings/model/keys/anthropic": { body: { key_set: true } },
    "PATCH /api/settings/model": {
      body: model({
        triage: job({ preset: "anthropic", key_set: true }),
        digest: job({ preset: "anthropic", key_set: true }),
      }),
    },
  });
  chooseProvider("anthropic");
  const next = screen.getByRole("button", { name: "Continue" });
  // A key is required and none is set yet.
  expect(next).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(next);
  expect(fetched.to("PATCH /api/settings/model")).toHaveLength(0);
  fill("Key", KEY);
  press("Save key");
  expect(await screen.findByText("A key is stored.")).toBeInTheDocument();
  expect(fetched.to("PUT /api/settings/model/keys/anthropic")[0]?.body).toEqual(
    { key: KEY },
  );
  expect(next).not.toHaveAttribute("aria-disabled");
  fireEvent.click(next);
  expect(
    await screen.findByRole("heading", { name: "Choose volume" }),
  ).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    triage: { preset: "anthropic" },
    digest: { preset: "anthropic" },
  });
  expect(document.body.innerHTML).not.toContain(KEY);
  expect(screen.queryByLabelText("Key")).not.toBeInTheDocument();
});

test("a required key typed and not saved lets Continue save it and go on", async () => {
  const fetched = await reachModel({
    "PUT /api/settings/model/keys/anthropic": { body: { key_set: true } },
    "PATCH /api/settings/model": { body: model() },
  });
  chooseProvider("anthropic");
  const next = screen.getByRole("button", { name: "Continue" });
  expect(next).toHaveAttribute("aria-disabled", "true");
  fill("Key", KEY);
  expect(next).not.toHaveAttribute("aria-disabled");
  fireEvent.click(next);
  await screen.findByRole("heading", { name: "Choose volume" });
  const order = fetched.calls
    .map((c) => `${c.method} ${c.path}`)
    .filter((c) => c.startsWith("PUT") || c.startsWith("PATCH"));
  expect(order).toEqual([
    "PUT /api/settings/model/keys/anthropic",
    "PATCH /api/settings/model",
  ]);
  expect(document.body.innerHTML).not.toContain(KEY);
});

test("a required key refused on Continue keeps the step, with Continue waiting for another", async () => {
  const fetched = await reachModel({
    "PUT /api/settings/model/keys/anthropic": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: {
          key: "Must be 1 to 500 ASCII letters, digits or symbols, with no spaces.",
        },
      },
    },
  });
  chooseProvider("anthropic");
  fill("Key", KEY);
  press("Continue");
  await screen.findByText(
    "Must be 1 to 500 ASCII letters, digits or symbols, with no spaces.",
  );
  const next = screen.getByRole("button", { name: "Continue" });
  await waitFor(() => {
    expect(next).toHaveAttribute("aria-disabled", "true");
  });
  fireEvent.click(next);
  expect(fetched.to("PUT /api/settings/model/keys/anthropic")).toHaveLength(1);
  expect(fetched.to("PATCH /api/settings/model")).toHaveLength(0);
  expect(
    screen.getByRole("heading", { name: "Choose a model provider" }),
  ).toBeInTheDocument();
  // A key typed again lets it go on.
  fill("Key", KEY);
  expect(next).not.toHaveAttribute("aria-disabled");
});

test("Continue waits while a key is on its way to the hub", async () => {
  const fetched = await reachModel({
    "PUT /api/settings/model/keys/custom": { hang: true },
  });
  chooseProvider("custom");
  fill("Address", "https://llm.example.org");
  fill("Model", "custom-model");
  fill("Key", KEY);
  press("Save key");
  const next = screen.getByRole("button", { name: "Continue" });
  await waitFor(() => {
    expect(next).toHaveAttribute("aria-disabled", "true");
  });
  fireEvent.click(next);
  expect(fetched.to("PATCH /api/settings/model")).toHaveLength(0);
});

test("none and continue runs both jobs without a model", async () => {
  const fetched = await reachModel({
    "GET /api/settings/model": {
      body: model({
        triage: job({ preset: "ollama" }),
        digest: job({ preset: "ollama" }),
      }),
    },
    "PATCH /api/settings/model": { body: model() },
  });
  expect(screen.getByLabelText("Provider")).toHaveValue("ollama");
  chooseProvider("");
  press("Continue");
  await screen.findByRole("heading", { name: "Choose volume" });
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    triage: { preset: null },
    digest: { preset: null },
  });
});

test("a provider without a key needs none to go on", async () => {
  const fetched = await reachModel({
    "PATCH /api/settings/model": {
      body: model({
        triage: job({ preset: "ollama" }),
        digest: job({ preset: "ollama" }),
      }),
    },
  });
  chooseProvider("ollama");
  expect(screen.getByText("This provider takes no key.")).toBeInTheDocument();
  expect(screen.getByLabelText("Address")).toHaveAttribute(
    "placeholder",
    "http://localhost:11434/v1",
  );
  expect(
    screen.getByText(
      "Inside the Panoptes container, localhost is the container itself. Use the address of the machine that runs the model.",
    ),
  ).toBeInTheDocument();
  // Ollama has no model of its own, so one must be named.
  const next = screen.getByRole("button", { name: "Continue" });
  expect(next).toHaveAttribute("aria-disabled", "true");
  expect(
    screen.getByText("This preset has no default model, so enter one."),
  ).toBeInTheDocument();
  fill("Model", "local-model");
  expect(next).not.toHaveAttribute("aria-disabled");
  fireEvent.click(next);
  await screen.findByRole("heading", { name: "Choose volume" });
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    triage: { preset: "ollama", model: "local-model" },
    digest: { preset: "ollama", model: "local-model" },
  });
});

test("needs an address for custom", async () => {
  const fetched = await reachModel({
    "PATCH /api/settings/model": {
      body: model({
        triage: job({ preset: "custom", base_url: "https://llm.example.org" }),
        digest: job({ preset: "custom", base_url: "https://llm.example.org" }),
      }),
    },
  });
  chooseProvider("custom");
  const next = screen.getByRole("button", { name: "Continue" });
  expect(next).toHaveAttribute("aria-disabled", "true");
  expect(
    screen.getByText("Custom needs the address of the server."),
  ).toBeInTheDocument();
  fill("Address", "https://llm.example.org");
  fill("Model", "custom-model");
  expect(next).not.toHaveAttribute("aria-disabled");
  fireEvent.click(next);
  await screen.findByRole("heading", { name: "Choose volume" });
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    triage: {
      preset: "custom",
      model: "custom-model",
      base_url: "https://llm.example.org",
    },
    digest: {
      preset: "custom",
      model: "custom-model",
      base_url: "https://llm.example.org",
    },
  });
});

test("shows the hub's refusal of the address and stays", async () => {
  await reachModel({
    "PATCH /api/settings/model": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: {
          "triage.base_url": "The address must start with http:// or https://.",
          "digest.base_url": "The address must start with http:// or https://.",
        },
      },
    },
  });
  chooseProvider("custom");
  fill("Address", "llm.example.org");
  fill("Model", "custom-model");
  press("Continue");
  expect(
    await screen.findByText("The address must start with http:// or https://."),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("Address")).toHaveAttribute(
    "aria-invalid",
    "true",
  );
  expect(
    screen.getByRole("heading", { name: "Choose a model provider" }),
  ).toBeInTheDocument();
});

test("the digest keeps the preset's own model when it has one", async () => {
  const fetched = await reachModel({
    "PATCH /api/settings/model": { body: model() },
  });
  chooseProvider("router");
  fill("Model", "router-model");
  press("Continue");
  await screen.findByRole("heading", { name: "Choose volume" });
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    triage: { preset: "router", model: "router-model" },
    digest: { preset: "router" },
  });
});

test("a preset with its own model shows no model field", async () => {
  await reachModel();
  chooseProvider("anthropic");
  expect(screen.queryByLabelText("Model")).not.toBeInTheDocument();
});

test("continue saves an optional key typed but not saved", async () => {
  const fetched = await reachModel({
    "PUT /api/settings/model/keys/custom": { body: { key_set: true } },
    "PATCH /api/settings/model": { body: model() },
  });
  chooseProvider("custom");
  fill("Address", "https://llm.example.org");
  fill("Model", "custom-model");
  fill("Key", KEY);
  press("Continue");
  await screen.findByRole("heading", { name: "Choose volume" });
  const order = fetched.calls
    .map((c) => `${c.method} ${c.path}`)
    .filter((c) => c.startsWith("PUT") || c.startsWith("PATCH"));
  expect(order).toEqual([
    "PUT /api/settings/model/keys/custom",
    "PATCH /api/settings/model",
  ]);
  // The hub keeps a key for a server of the owner's for one address alone.
  expect(fetched.to("PUT /api/settings/model/keys/custom")[0]?.body).toEqual({
    key: KEY,
    base_url: "https://llm.example.org",
  });
  expect(document.body.innerHTML).not.toContain(KEY);
});

test("a refused optional key stays on the step", async () => {
  const fetched = await reachModel({
    "PUT /api/settings/model/keys/custom": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: {
          key: "Must be 1 to 500 ASCII letters, digits or symbols, with no spaces.",
        },
      },
    },
  });
  chooseProvider("custom");
  fill("Address", "https://llm.example.org");
  fill("Model", "custom-model");
  fill("Key", KEY);
  press("Continue");
  expect(
    await screen.findByText(
      "Must be 1 to 500 ASCII letters, digits or symbols, with no spaces.",
    ),
  ).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")).toHaveLength(0);
  expect(
    screen.getByRole("heading", { name: "Choose a model provider" }),
  ).toBeInTheDocument();
});

test("skips without a model", async () => {
  const fetched = await reachModel();
  chooseProvider("anthropic");
  press("Skip, run without a model");
  expect(
    await screen.findByRole("heading", { name: "Choose volume" }),
  ).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")).toHaveLength(0);
  expect(fetched.to("PUT /api/settings/model/keys/anthropic")).toHaveLength(0);
});

test("chooses privacy before the model, then volume, and goes on to notifications", async () => {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": [
      authState({ signed_in: true, setup_complete: false }),
      authState({ signed_in: true, setup_complete: true }),
    ],
    "GET /api/setup/docker": { body: docker },
    "GET /api/sources": { body: { sources: [] } },
    "POST /api/setup/home-assistant/skip": { status: 204 },
    "GET /api/settings/presets": { body: { presets } },
    "GET /api/settings/model": { body: model() },
    "GET /api/settings/volume": { body: { preset: "balanced" } },
    "GET /api/settings/pipeline": { body: pipeline },
    "GET /api/settings/volume/preview": { body: preview },
    "PUT /api/settings/volume": {
      body: {
        ...pipeline,
        values: { interval_seconds: 900, min_level: 40 },
        preset: "frugal",
      },
    },
    "PATCH /api/settings/model": { body: model({ privacy: "strict" }) },
    [`GET ${NOTIFICATIONS}`]: { body: notifications() },
    "POST /api/setup/finish": { status: 204 },
  });
  render(<App />);
  await chooseScratch();
  await screen.findByRole("heading", { name: "Confirm the Docker host" });
  press("Continue");
  await screen.findByRole("heading", { name: "Add Home Assistant" });
  press("Skip for now");
  // Privacy comes before the model step, so that Strict is set before
  // anything can be sent.
  await screen.findByRole("heading", { name: "Choose privacy" });
  expect(
    screen.getByText(
      "What is hidden from the model, chosen before anything is sent to it.",
    ),
  ).toBeInTheDocument();
  // Before the first read is made, what it costs: no cap is set here.
  expect(
    await screen.findByText(/^When Panoptes first reads your hosts/),
  ).toHaveTextContent(
    "When Panoptes first reads your hosts, what it finds is sent to the model at once, so that the first look can say what needs you. No monthly cap on spending is set; you can set one in Settings, Spending.",
  );
  const strict = await screen.findByRole("radio", { name: "Strict" });
  fireEvent.click(strict);
  expect(await screen.findByText("Strict is set.")).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    privacy: "strict",
  });
  expect(strict).toBeChecked();
  expect(screen.getByText("Strict does not hide:")).toBeInTheDocument();
  press("Continue");
  await screen.findByRole("heading", { name: "Choose a model provider" });
  press("Skip, run without a model");
  await screen.findByRole("heading", { name: "Choose volume" });
  expect(
    screen.getByText("How much is sent to the model."),
  ).toBeInTheDocument();
  const balanced = await screen.findByRole("radio", {
    name: "Balanced (default)",
  });
  expect(balanced).toBeChecked();
  // The wizard offers the presets only.
  expect(
    screen.queryByRole("radio", { name: "Custom" }),
  ).not.toBeInTheDocument();
  const frugal = screen.getByRole("radio", { name: "Frugal" });
  // A hub that has just started has no runs to estimate from.
  expect(
    screen.getByText(
      "Nothing recorded yet to estimate from; the estimate appears after the first runs.",
    ),
  ).toBeInTheDocument();
  expect(screen.queryByText(/Last 24 hours/)).toBeNull();
  fireEvent.click(frugal);
  expect(await screen.findByText("Frugal is set.")).toBeInTheDocument();
  expect(fetched.to("PUT /api/settings/volume")[0]?.body).toEqual({
    preset: "frugal",
  });
  expect(frugal).toBeChecked();
  expect(fetched.to("POST /api/setup/finish")).toHaveLength(0);
  press("Continue");
  await screen.findByRole("heading", { name: "Add a notification channel" });
  expect(
    screen.getByText(/Panoptes sends alerts, the daily digest/),
  ).toHaveTextContent(
    "The first message for each host is its first look: what was already wrong when Panoptes started watching it.",
  );
  press("Finish setup");
  expect(
    await screen.findByRole("heading", { level: 1, name: "Today" }),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/setup/finish")).toHaveLength(1);
});

test("shows step 7 of 9 on a phone", async () => {
  await reachModel();
  expect(screen.getByText("Step 7 of 9: Model provider")).toBeInTheDocument();
});

async function reachVolume(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = await reachModel(extra);
  press("Skip, run without a model");
  await screen.findByRole("heading", { name: "Choose volume" });
  await screen.findByRole("radio", { name: "Frugal" });
  return fetched;
}

test("continue waits for a volume save in flight", async () => {
  const fetched = await reachVolume({
    "PUT /api/settings/volume": { hang: true },
  });
  const next = screen.getByRole("button", { name: "Continue" });
  expect(next).not.toHaveAttribute("aria-disabled");
  fireEvent.click(screen.getByRole("radio", { name: "Frugal" }));
  await vi.waitFor(() => {
    expect(next).toHaveAttribute("aria-disabled", "true");
  });
  fireEvent.click(next);
  expect(
    screen.queryByRole("heading", { name: "Add a notification channel" }),
  ).not.toBeInTheDocument();
  expect(fetched.to(`GET ${NOTIFICATIONS}`)).toHaveLength(0);
});

test("continue waits for a privacy save in flight", async () => {
  await reachPrivacy({
    "PATCH /api/settings/model": { hang: true },
  });
  const next = screen.getByRole("button", { name: "Continue" });
  fireEvent.click(screen.getByRole("radio", { name: "Strict" }));
  await vi.waitFor(() => {
    expect(next).toHaveAttribute("aria-disabled", "true");
  });
  fireEvent.click(next);
  expect(
    screen.queryByRole("heading", { name: "Choose a model provider" }),
  ).not.toBeInTheDocument();
});

test("custom values are named and no preset is checked", async () => {
  await reachVolume({
    "GET /api/settings/volume": { body: { preset: "custom" } },
  });
  expect(
    screen.getByText(
      "You have custom values; choosing a preset replaces them.",
    ),
  ).toBeInTheDocument();
  for (const radio of screen.getAllByRole("radio", {
    name: /Frugal|Balanced|Thorough/,
  })) {
    expect(radio).not.toBeChecked();
  }
});

test("a preset is not called custom", async () => {
  await reachVolume();
  expect(
    screen.queryByText(
      "You have custom values; choosing a preset replaces them.",
    ),
  ).not.toBeInTheDocument();
});

async function reachNotifications(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = await reachVolume({
    "GET /api/auth/state": [
      authState({ signed_in: true, setup_complete: false }),
      authState({ signed_in: true, setup_complete: true }),
    ],
    [`GET ${NOTIFICATIONS}`]: { body: notifications() },
    "POST /api/setup/finish": { status: 204 },
    ...extra,
  });
  press("Continue");
  await screen.findByRole("heading", { name: "Add a notification channel" });
  await screen.findByRole("form", { name: "Add a channel" });
  return fetched;
}

function addPushover(name = "Phone") {
  fireEvent.click(screen.getByLabelText("Pushover"));
  fill("Name", name);
  fill("User key", USER_KEY);
  fill("App token", APP_TOKEN);
  press("Add channel");
}

test("the notifications step says what it sends and takes all three kinds by default", async () => {
  await reachNotifications();
  expect(
    screen.getByText(
      "Panoptes sends alerts, the daily digest and system notices to the channels you add here. You can add more in Settings. The first message for each host is its first look: what was already wrong when Panoptes started watching it.",
    ),
  ).toBeInTheDocument();
  expect(screen.getByText("Step 9 of 9: Notifications")).toBeInTheDocument();
  const steps = screen.getByRole("list", { name: "Steps" });
  expect(within(steps).getAllByRole("listitem")[8]).toHaveAttribute(
    "aria-current",
    "step",
  );
  for (const name of ["Alerts", "The digest", "System notices"]) {
    expect(screen.getByLabelText(name)).toBeChecked();
  }
  expect(
    screen.getByRole("button", { name: "Skip for now" }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Finish setup" }),
  ).toBeInTheDocument();
});

test("adds a channel and sends a test", async () => {
  const fetched = await reachNotifications({
    [`POST ${NOTIFICATIONS}/channels`]: { status: 201, body: channel() },
    [`POST ${NOTIFICATIONS}/channels/1/test`]: {
      body: { outcome: "sent", sentence: null },
    },
  });
  addPushover();
  expect(await screen.findByText("Phone is added.")).toBeInTheDocument();
  expect(fetched.to(`POST ${NOTIFICATIONS}/channels`)[0]?.body).toEqual({
    name: "Phone",
    kind: "pushover",
    alerts: true,
    digest: true,
    notices: true,
    pushover: {
      user_key: USER_KEY,
      app_token: APP_TOKEN,
      device: null,
      priority: 0,
    },
  });
  const list = screen.getByRole("list", { name: "Channels" });
  expect(within(list).getByText("Phone")).toBeInTheDocument();
  // The channel joins the list from the add itself.
  expect(fetched.to(`GET ${NOTIFICATIONS}`)).toHaveLength(1);
  press("Send test to Phone");
  expect(await screen.findByText("The test was sent.")).toBeInTheDocument();
  expect(fetched.to(`POST ${NOTIFICATIONS}/channels/1/test`)).toHaveLength(1);
  // With a channel there is nothing to skip.
  expect(
    screen.queryByRole("button", { name: "Skip for now" }),
  ).not.toBeInTheDocument();
  press("Finish setup");
  expect(
    await screen.findByRole("heading", { level: 1, name: "Today" }),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/setup/finish")).toHaveLength(1);
});

test("a test the hub could not send shows its sentence as text", async () => {
  await reachNotifications({
    [`GET ${NOTIFICATIONS}`]: { body: notifications([channel()]) },
    [`POST ${NOTIFICATIONS}/channels/1/test`]: {
      body: { outcome: "failed", sentence: "<b>x</b>" },
    },
  });
  press("Send test to Phone");
  expect(await screen.findByText("Not sent: <b>x</b>")).toBeInTheDocument();
});

test("skip finishes without a channel", async () => {
  const fetched = await reachNotifications();
  press("Skip for now");
  expect(
    await screen.findByRole("heading", { level: 1, name: "Today" }),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/setup/finish")).toHaveLength(1);
  expect(fetched.to(`POST ${NOTIFICATIONS}/channels`)).toHaveLength(0);
});

test("finish waits for a save", async () => {
  const fetched = await reachNotifications({
    [`POST ${NOTIFICATIONS}/channels`]: { hang: true },
  });
  const finish = screen.getByRole("button", { name: "Finish setup" });
  expect(finish).not.toHaveAttribute("aria-disabled");
  addPushover();
  await vi.waitFor(() => {
    expect(finish).toHaveAttribute("aria-disabled", "true");
  });
  fireEvent.click(finish);
  expect(fetched.to("POST /api/setup/finish")).toHaveLength(0);
});

test("a channel's secrets are not left in the page after adding", async () => {
  const added = channel({ id: 4, name: "Mail", kind: "email" });
  const fetched = await reachNotifications({
    [`POST ${NOTIFICATIONS}/channels`]: { status: 201, body: added },
  });
  fireEvent.click(screen.getByLabelText("Email"));
  fill("Name", "Mail");
  fill("Server", "smtp.example.org");
  fill("Port", "587");
  fill("User name", "owner");
  fill("Password", PASSWORD);
  fill("Sender", "panoptes@example.org");
  fill("Recipient", "owner@example.org");
  expect(screen.getByLabelText("Sender name")).toHaveValue("Panoptes");
  expect(screen.getByLabelText("Password")).toHaveAttribute("type", "password");
  press("Add channel");
  expect(await screen.findByText("Mail is added.")).toBeInTheDocument();
  expect(screen.getByLabelText("Password")).toHaveValue("");
  for (const input of document.querySelectorAll("input")) {
    expect(input.value).not.toBe(PASSWORD);
  }
  expect(document.body.innerHTML).not.toContain(PASSWORD);
  expect(
    (
      fetched.to(`POST ${NOTIFICATIONS}/channels`)[0]?.body as {
        email: unknown;
      }
    ).email,
  ).toMatchObject({ password: PASSWORD, sender_name: "Panoptes" });
});

test("a refused channel stays on the step with the hub's sentence and no secret", async () => {
  await reachNotifications({
    [`POST ${NOTIFICATIONS}/channels`]: {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: { name: "A channel with this name exists." },
      },
    },
  });
  addPushover();
  expect(
    await screen.findByText("A channel with this name exists."),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("User key")).toHaveValue("");
  expect(document.body.innerHTML).not.toContain(USER_KEY);
  expect(
    screen.getByRole("heading", { name: "Add a notification channel" }),
  ).toBeInTheDocument();
});

// A step is one panel under the bar of the steps: its heading, what it asks,
// and what completes it at its foot.
function expectPanelStep(name: string) {
  const heading = screen.getByRole("heading", { level: 2, name });
  const step = heading.closest(".wiz-step");
  expect(step, name).toHaveClass("panel");
  expect(step?.parentElement).toBe(screen.getByRole("main"));
  expect(step?.parentElement).toHaveClass("wiz-main");
  expect(
    Array.from(step?.children ?? []).map((part) => part.tagName),
    name,
  ).toEqual(["DIV", "DIV", "FOOTER"].slice(0, step?.children.length));
  expect(step?.firstElementChild).toHaveClass("wiz-head");
  expect(deletedClassesIn(), name).toEqual([]);
}

test("the steps stand in the bar along the top, where the app's pages do", async () => {
  stubApi({
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": { body: docker },
  });
  render(<App />);
  await chooseScratch();
  await screen.findByRole("heading", { name: "Confirm the Docker host" });
  const bar = screen.getByRole("banner");
  expect(bar).toHaveClass("masthead");
  expect(bar.parentElement).toHaveClass("gate", "wiz");
  const main = screen.getByRole("main");
  expect(
    within(main).getByRole("heading", { level: 1, name: "Set up Panoptes" }),
  ).toBeInTheDocument();
  expect(main).toHaveTextContent(
    "About five minutes. Panoptes only reads what it watches, and sends something only to the model and the channels you choose.",
  );
  const steps = screen.getByRole("list", { name: "Steps" });
  expect(bar).toContainElement(steps);
  expect(ruleFor(".wiz-steps")).toMatch(/border-radius: 999px;/);
  expect(ruleFor(".wiz-steps li.now")).toMatch(/background: var\(--ink\);/);
  // Only the step now has the room for its words, so it says where the owner
  // is, and the others give theirs to a pointer. None takes the keyboard: there
  // is nothing to do on one, and each would be a stop before the form.
  const items = within(steps).getAllByRole("listitem");
  expect(items[3]).not.toHaveAttribute("data-tip");
  expect(items[3]?.querySelector(".sr")).toBeNull();
  expect(items[3]).toHaveTextContent(/^4Docker host$/);
  expect(bar.querySelectorAll("[tabindex]")).toHaveLength(0);
  expect(items[4]).toHaveAttribute("data-tip", "Home Assistant");
  expect(items[4]?.querySelector(".sr")).toHaveTextContent("Home Assistant");
  expect(document.querySelector(".tip")).toBeNull();
  await act(() => {
    fireEvent.mouseOver(items[4] as HTMLElement);
  });
  expect(document.querySelector(".tip")).toHaveTextContent(/^Home Assistant$/);
  // The mark and the name, as the bar has them, with the disc in ink.
  expect(bar.querySelector("svg.gate-mark")).not.toHaveClass("needs");
  expect(bar.querySelector(".gate-name")).toHaveTextContent("Panoptes");
  // Nothing to navigate to until setup is finished.
  expect(screen.queryByRole("navigation")).toBeNull();
  expect(within(bar).queryByRole("link")).toBeNull();
  expect(document.title).toBe("Set up · Panoptes");
});

test("a step done has a tick, the step now its number, and the phone's line says both", async () => {
  stubApi({
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": { body: docker },
  });
  render(<App />);
  await chooseScratch();
  await screen.findByRole("heading", { name: "Confirm the Docker host" });
  const items = within(
    screen.getByRole("list", { name: "Steps" }),
  ).getAllByRole("listitem");
  expect(items[0]).toHaveClass("done");
  expect(items[0]?.querySelector(".wiz-n svg")).not.toBeNull();
  expect(items[0]?.querySelector(".wiz-n")).toHaveAttribute(
    "aria-hidden",
    "true",
  );
  expect(items[3]).toHaveClass("now");
  expect(items[3]?.querySelector(".wiz-n")).toHaveTextContent("4");
  expect(items[4]?.className).toBe("");
  const bars = document.querySelector(".wiz-progress");
  expect(bars).toHaveAttribute("aria-hidden", "true");
  expect(bars?.querySelectorAll(".on")).toHaveLength(4);
  expect(bars?.children).toHaveLength(9);
});

test("every step is one panel", async () => {
  await reachRecoveryCodes({
    "GET /api/setup/docker": { body: docker },
    "GET /api/sources": { body: { sources: [] } },
    "POST /api/setup/home-assistant/skip": { status: 204 },
    "GET /api/settings/presets": { body: { presets } },
    "GET /api/settings/model": { body: model() },
    "GET /api/settings/volume": { body: { preset: "balanced" } },
    "GET /api/settings/pipeline": { body: pipeline },
    "GET /api/settings/volume/preview": { body: preview },
    [`GET ${NOTIFICATIONS}`]: { body: notifications() },
  });
  expectPanelStep("Save your recovery codes");
  fireEvent.click(screen.getByLabelText("I have saved these codes"));
  press("Continue");
  await screen.findByRole("heading", { name: "How to set up" });
  expectPanelStep("How to set up");
  press("Start from scratch");
  await screen.findByText("Reachable");
  expectPanelStep("Confirm the Docker host");
  press("Continue");
  await screen.findByRole("button", { name: "Skip for now" });
  expectPanelStep("Add Home Assistant");
  press("Skip for now");
  await screen.findByRole("radio", { name: "Strict" });
  expectPanelStep("Choose privacy");
  press("Continue");
  await screen.findByLabelText("Provider");
  expectPanelStep("Choose a model provider");
  press("Skip, run without a model");
  await screen.findByRole("radio", { name: "Frugal" });
  expectPanelStep("Choose volume");
  press("Continue");
  await screen.findByRole("form", { name: "Add a channel" });
  expectPanelStep("Add a notification channel");
});

test("the account step opens like sign-in: the brand head, one panel and no sidebar", async () => {
  stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({ account: false, csrf: "token-start" }),
  });
  render(<App />);
  const heading = await screen.findByRole("heading", {
    level: 1,
    name: "Create the owner's account",
  });
  expect(document.querySelector("header")).toBeNull();
  expect(screen.queryByRole("navigation")).not.toBeInTheDocument();
  expect(screen.queryByRole("list", { name: "Steps" })).not.toBeInTheDocument();
  const column = screen.getByRole("main").firstElementChild as HTMLElement;
  const [brand, card] = Array.from(column.children);
  expect(brand?.querySelector(".gate-name")).toHaveTextContent("Panoptes");
  expect(brand?.querySelector(".gate-tag")).toHaveTextContent(
    "Watches your hosts and tells you only what needs you.",
  );
  expect(card).toHaveClass("panel", "gate-panel");
  expect(card).toContainElement(heading);
  expect(deletedClassesIn()).toEqual([]);
  expect(
    within(card as HTMLElement).getByText(
      "Step 1 of 9. This is the only account, and the hub's settings are reached through it.",
    ),
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Continue" })).toHaveClass(
    "primary",
    "block",
  );
  expect(
    screen.getByText(/The hub prints it in its log when it starts/),
  ).toBeInTheDocument();
  expect(await screen.findByText("0.1.0.dev0")).toBeInTheDocument();
  expect(document.querySelector(".gate-foot")).toHaveTextContent(
    "Hub 0.1.0.dev0, first start",
  );
});

test("a refusal on the account step is the same neutral notice", async () => {
  stubApi({
    "GET /api/auth/state": authState({ account: false }),
    "POST /api/setup/account": {
      status: 403,
      body: { detail: "That setup code is not right." },
    },
  });
  render(<App />);
  await screen.findByRole("heading", { name: "Create the owner's account" });
  fill("Setup code", "wrong");
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Repeat the password", "a long synthetic passphrase");
  press("Continue");
  const notice = await screen.findByRole("alert");
  expect(notice).toHaveClass("gate-note");
  expect(notice).not.toHaveClass("error");
});

test("the first two steps are panels too", async () => {
  stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({ account: false, csrf: "token-start" }),
    "POST /api/setup/account": { body: account },
  });
  render(<App />);
  await screen.findByRole("heading", { name: "Create the owner's account" });
  fill("Setup code", "abcde-fghjk");
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Repeat the password", "a long synthetic passphrase");
  press("Continue");
  await screen.findByRole("heading", { name: "Add a second factor" });
  expectPanelStep("Add a second factor");
});

test("the Docker host's reach is a state with its mark", async () => {
  stubApi({
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": [
      { body: { ...docker, reachable: false } },
      { body: { ...docker, reachable: null } },
    ],
  });
  render(<App />);
  await chooseScratch();
  // Out of reach, which is said in red.
  expect(await screen.findByText("Not reachable")).toHaveClass(
    "state",
    "s-serious",
  );
  press("Check again");
  expect(await screen.findByText("Not checked yet")).toHaveClass(
    "state",
    "s-quiet",
  );
});

test("a Docker host that answers is fine, in green", async () => {
  stubApi({
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": { body: docker },
  });
  render(<App />);
  await chooseScratch();
  expect(await screen.findByText("Reachable")).toHaveClass("state", "s-ok");
});

test("the first read's cost names the monthly cap when there is one", () => {
  expect(firstReadSpend("25.00")).toBe(
    "When Panoptes first reads your hosts, what it finds is sent to the model at once, so that the first look can say what needs you. It is held to the monthly cap on spending of $25.00.",
  );
});

test("a key the provider refuses is said and does not hold the step", async () => {
  const fetched = await reachModel({
    "PUT /api/settings/model/keys/anthropic": { body: { key_set: true } },
    "POST /api/settings/model/keys/anthropic/test": {
      body: {
        ok: false,
        level: "fail",
        outcome: "auth",
        sentence: "The model provider refused the key.",
      },
    },
    "PATCH /api/settings/model": {
      body: model({
        triage: job({ preset: "anthropic", key_set: true }),
        digest: job({ preset: "anthropic", key_set: true }),
      }),
    },
  });
  chooseProvider("anthropic");
  fill("Key", KEY);
  press("Save key");
  expect(
    await screen.findByText(
      "The model provider refused the key. The key is saved: replace it if it is wrong.",
    ),
  ).toBeInTheDocument();
  expect(
    fetched.to("POST /api/settings/model/keys/anthropic/test")[0]?.body,
  ).toHaveProperty("model");
  // The owner may set up the hub before the provider can be reached.
  const next = screen.getByRole("button", { name: "Continue" });
  expect(next).not.toHaveAttribute("aria-disabled");
  fireEvent.click(next);
  expect(
    await screen.findByRole("heading", { name: "Choose volume" }),
  ).toBeInTheDocument();
});

const STOPPED =
  "The hub did not answer, so a change may not be saved. Reload to see what the hub has.";

test.each([
  ["key", "PUT /api/settings/model/keys/custom", 0],
  ["settings", "PATCH /api/settings/model", 1],
])(
  "the model step stops when the hub does not answer for its %s",
  async (_, silent, patches) => {
    const fetched = await reachModel({
      "PUT /api/settings/model/keys/custom": { body: { key_set: true } },
      "POST /api/settings/model/keys/custom/test": { hang: true },
      "PATCH /api/settings/model": { body: model() },
      [silent]: { hang: true },
    });
    chooseProvider("custom");
    fill("Address", "https://llm.example.org");
    fill("Model", "custom-model");
    fill("Key", KEY);
    vi.useFakeTimers();
    press("Continue");
    await act(() => vi.advanceTimersByTimeAsync(29_999).then(() => undefined));
    expect(screen.queryByRole("alert")).toBeNull();
    await act(() => vi.advanceTimersByTimeAsync(2).then(() => undefined));
    expect(
      screen.getAllByRole("alert").map((said) => said.textContent),
    ).toEqual([STOPPED]);
    press("Continue");
    press("Skip, run without a model");
    await act(() => vi.advanceTimersByTimeAsync(1).then(() => undefined));
    expect(
      screen.getByRole("heading", { name: "Choose a model provider" }),
    ).toBeInTheDocument();
    expect(fetched.to("PATCH /api/settings/model")).toHaveLength(patches);
    const reload = vi.fn();
    vi.stubGlobal("location", { reload });
    press("Reload");
    expect(reload).toHaveBeenCalledOnce();
  },
);

test("the privacy step stops too when the hub does not answer", async () => {
  await reachPrivacy({ "PATCH /api/settings/model": { hang: true } });
  vi.useFakeTimers();
  fireEvent.click(screen.getByRole("radio", { name: "Strict" }));
  await act(() => vi.advanceTimersByTimeAsync(30_001).then(() => undefined));
  expect(screen.getByRole("alert")).toHaveTextContent(STOPPED);
  press("Continue");
  expect(
    screen.getByRole("heading", { name: "Choose privacy" }),
  ).toBeInTheDocument();
});

const passes = (ms: number) =>
  act(() => vi.advanceTimersByTimeAsync(ms).then(() => undefined));

async function staysOnTheModelStep(fetched: { to: (s: string) => unknown[] }) {
  expect(screen.getByRole("alert")).toHaveTextContent(STOPPED);
  const next = screen.getByRole("button", { name: "Continue" });
  expect(next).toHaveAttribute("aria-disabled", "true");
  press("Continue");
  // Enter in a field submits without the button.
  fireEvent.submit(next.closest("form") as HTMLFormElement);
  await passes(1);
  expect(
    screen.getByRole("heading", { name: "Choose a model provider" }),
  ).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")).toHaveLength(0);
}

test("a key's removal that is not answered keeps the model step", async () => {
  const stored = job({ preset: "anthropic", key_set: true });
  const fetched = await reachModel({
    "GET /api/settings/model": {
      body: model({ triage: stored, digest: stored }),
    },
    "DELETE /api/settings/model/keys/anthropic": { hang: true },
    "PATCH /api/settings/model": { body: model() },
  });
  vi.useFakeTimers();
  press("Remove key");
  press("Remove");
  await passes(30_001);
  await staysOnTheModelStep(fetched);
});

test("another provider does not get past a key's save that was not answered", async () => {
  const fetched = await reachModel({
    "PUT /api/settings/model/keys/custom": { hang: true },
    "PATCH /api/settings/model": { body: model() },
  });
  chooseProvider("custom");
  fill("Key", KEY);
  vi.useFakeTimers();
  press("Save key");
  await passes(30_001);
  chooseProvider("none");
  await staysOnTheModelStep(fetched);
});

test("a stop that comes after the model step was skipped keeps the volume step", async () => {
  const fetched = await reachModel({
    "PUT /api/settings/model/keys/custom": { hang: true },
  });
  chooseProvider("custom");
  fill("Key", KEY);
  vi.useFakeTimers();
  press("Save key");
  press("Skip, run without a model");
  await passes(30_001);
  expect(screen.getByRole("alert")).toHaveTextContent(STOPPED);
  const next = screen.getByRole("button", { name: "Continue" });
  expect(next).toHaveAttribute("aria-disabled", "true");
  press("Continue");
  await passes(1);
  expect(
    screen.getByRole("heading", { name: "Choose volume" }),
  ).toBeInTheDocument();
  expect(fetched.to(`GET ${NOTIFICATIONS}`)).toHaveLength(0);
});
