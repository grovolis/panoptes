import { fireEvent, render, screen, within } from "@testing-library/preact";
import { expect, test, vi } from "vitest";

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
const docker = {
  configured: true,
  name: "test-host",
  watching: true,
  reachable: true,
  containers: 3,
  error: null,
};

const KEY = "test-key-not-real";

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
  after_restart: ["interval_seconds"],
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

async function reachModel(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": { body: docker },
    "GET /api/settings/presets": { body: { presets } },
    "GET /api/settings/model": { body: model() },
    "GET /api/settings/volume": { body: { preset: "balanced" } },
    "GET /api/settings/pipeline": { body: pipeline },
    "GET /api/settings/volume/preview": { body: preview },
    ...extra,
  });
  render(<App />);
  await screen.findByRole("heading", { name: "Confirm the Docker host" });
  press("Continue");
  await screen.findByRole("heading", { name: "Choose a model provider" });
  await screen.findByLabelText("Provider");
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
  await screen.findByRole("heading", { name: "Create your account" });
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
  await screen.findByRole("heading", { name: "Create your account" });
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
  await screen.findByRole("heading", { name: "Create your account" });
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
  await screen.findByRole("heading", { name: "Create your account" });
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
    await screen.findByRole("heading", { name: "Create your account" }),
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
    "GET /api/settings/presets": { body: { presets } },
    "GET /api/settings/model": { body: model() },
  });
  render(<App />);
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
  expect(
    await screen.findByRole("heading", { name: "Choose a model provider" }),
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

test("lists the model and volume steps and only Home Assistant and Notifications as later", async () => {
  stubApi({
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": { body: docker },
  });
  render(<App />);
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
    "5Model provider",
    "6Volume and privacy",
  ]);
  expect(within(steps).getAllByRole("listitem")[3]).toHaveAttribute(
    "aria-current",
    "step",
  );
  const later = screen.getByRole("list", { name: "In a later version" });
  expect(
    within(later)
      .getAllByRole("listitem")
      .map((item) => item.textContent),
  ).toEqual(["Home Assistant", "Notifications"]);
  expect(within(later).queryAllByRole("textbox")).toHaveLength(0);
  expect(within(later).queryAllByRole("button")).toHaveLength(0);
  expect(screen.getByText("Step 4 of 6: Docker host")).toBeInTheDocument();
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
  expect(
    await screen.findByText("<img src=x onerror=alert(1)>"),
  ).toBeInTheDocument();
  expect(screen.getByText("<b>refused</b>")).toBeInTheDocument();
  expect(container.querySelector("img")).toBeNull();
  for (const bold of container.querySelectorAll("b")) {
    expect(bold.textContent).not.toBe("refused");
  }
});

test("the wizard resumed at the Docker step points to new recovery codes", async () => {
  stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": { body: docker },
  });
  render(<App />);
  await screen.findByRole("heading", { name: "Confirm the Docker host" });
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
    screen.queryByRole("complementary", { name: "Panoptes" }),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", { name: "Back to setup" }));
  expect(
    await screen.findByRole("heading", { name: "Confirm the Docker host" }),
  ).toBeInTheDocument();
});

test("the wizard reached step by step does not point to new recovery codes", async () => {
  await reachRecoveryCodes({ "GET /api/setup/docker": { body: docker } });
  fireEvent.click(screen.getByLabelText("I have saved these codes"));
  press("Continue");
  await screen.findByRole("heading", { name: "Confirm the Docker host" });
  expect(
    screen.queryByText(/If you did not save your recovery codes/),
  ).not.toBeInTheDocument();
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
  expect(within(steps).getAllByRole("listitem")[4]).toHaveAttribute(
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
  expect(await screen.findByText("A key is set.")).toBeInTheDocument();
  expect(fetched.to("PUT /api/settings/model/keys/anthropic")[0]?.body).toEqual(
    { key: KEY },
  );
  expect(next).not.toHaveAttribute("aria-disabled");
  fireEvent.click(next);
  expect(
    await screen.findByRole("heading", { name: "Choose volume and privacy" }),
  ).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    triage: { preset: "anthropic" },
    digest: { preset: "anthropic" },
  });
  expect(document.body.innerHTML).not.toContain(KEY);
  expect(screen.queryByLabelText("Key")).not.toBeInTheDocument();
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
  await screen.findByRole("heading", { name: "Choose volume and privacy" });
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
  await screen.findByRole("heading", { name: "Choose volume and privacy" });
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
  await screen.findByRole("heading", { name: "Choose volume and privacy" });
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
  await screen.findByRole("heading", { name: "Choose volume and privacy" });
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
  await screen.findByRole("heading", { name: "Choose volume and privacy" });
  const order = fetched.calls
    .map((c) => `${c.method} ${c.path}`)
    .filter((c) => c.startsWith("PUT") || c.startsWith("PATCH"));
  expect(order).toEqual([
    "PUT /api/settings/model/keys/custom",
    "PATCH /api/settings/model",
  ]);
  expect(fetched.to("PUT /api/settings/model/keys/custom")[0]?.body).toEqual({
    key: KEY,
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
    await screen.findByRole("heading", { name: "Choose volume and privacy" }),
  ).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")).toHaveLength(0);
  expect(fetched.to("PUT /api/settings/model/keys/anthropic")).toHaveLength(0);
});

test("chooses volume and privacy and finishes", async () => {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": [
      authState({ signed_in: true, setup_complete: false }),
      authState({ signed_in: true, setup_complete: true }),
    ],
    "GET /api/setup/docker": { body: docker },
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
    "POST /api/setup/finish": { status: 204 },
  });
  render(<App />);
  await screen.findByRole("heading", { name: "Confirm the Docker host" });
  press("Continue");
  await screen.findByRole("heading", { name: "Choose a model provider" });
  press("Skip, run without a model");
  await screen.findByRole("heading", { name: "Choose volume and privacy" });
  expect(
    screen.getByText(
      "How much is sent to the model, and what is hidden from it.",
    ),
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
  expect(
    await screen.findByText(
      "Frugal is set. The change to seconds between runs applies after the hub restarts.",
    ),
  ).toBeInTheDocument();
  expect(fetched.to("PUT /api/settings/volume")[0]?.body).toEqual({
    preset: "frugal",
  });
  expect(frugal).toBeChecked();
  const strict = screen.getByRole("radio", { name: "Strict" });
  fireEvent.click(strict);
  expect(await screen.findByText("Strict is set.")).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    privacy: "strict",
  });
  expect(strict).toBeChecked();
  expect(screen.getByText("Strict does not hide:")).toBeInTheDocument();
  press("Finish setup");
  expect(
    await screen.findByRole("heading", { level: 1, name: "Dashboard" }),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/setup/finish")).toHaveLength(1);
});

test("shows step 5 of 6 on a phone", async () => {
  await reachModel();
  expect(screen.getByText("Step 5 of 6: Model provider")).toBeInTheDocument();
});

async function reachVolume(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = await reachModel(extra);
  press("Skip, run without a model");
  await screen.findByRole("heading", { name: "Choose volume and privacy" });
  await screen.findByRole("radio", { name: "Frugal" });
  return fetched;
}

test("finish waits for a volume save in flight", async () => {
  const fetched = await reachVolume({
    "PUT /api/settings/volume": { hang: true },
    "POST /api/setup/finish": { status: 204 },
  });
  const finish = screen.getByRole("button", { name: "Finish setup" });
  expect(finish).not.toHaveAttribute("aria-disabled");
  fireEvent.click(screen.getByRole("radio", { name: "Frugal" }));
  await vi.waitFor(() => {
    expect(finish).toHaveAttribute("aria-disabled", "true");
  });
  fireEvent.click(finish);
  expect(fetched.to("POST /api/setup/finish")).toHaveLength(0);
});

test("finish waits for a privacy save in flight", async () => {
  const fetched = await reachVolume({
    "PATCH /api/settings/model": { hang: true },
    "POST /api/setup/finish": { status: 204 },
  });
  const finish = screen.getByRole("button", { name: "Finish setup" });
  fireEvent.click(screen.getByRole("radio", { name: "Strict" }));
  await vi.waitFor(() => {
    expect(finish).toHaveAttribute("aria-disabled", "true");
  });
  fireEvent.click(finish);
  expect(fetched.to("POST /api/setup/finish")).toHaveLength(0);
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
