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

async function reachSecondFactor(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({ account: false, csrf: "token-start" }),
    "POST /api/setup/account": { body: account },
    "POST /api/setup/second-factor": { body: recovery },
    ...extra,
  });
  render(<App />);
  await screen.findByRole("heading", { name: "1. Your account" });
  fill("Setup code", "abcde-fghjk");
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Repeat the password", "a long synthetic passphrase");
  press("Continue");
  await screen.findByRole("heading", { name: "2. Second factor" });
  return fetched;
}

async function reachRecoveryCodes(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = await reachSecondFactor(extra);
  fill("Code from your authenticator", "123456");
  press("Confirm");
  await screen.findByRole("heading", { name: "3. Recovery codes" });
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
  await screen.findByRole("heading", { name: "1. Your account" });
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
    screen.queryByRole("heading", { name: "2. Second factor" }),
  ).not.toBeInTheDocument();
});

test("two passwords that differ are refused before anything is sent", async () => {
  const fetched = stubApi({
    "GET /api/auth/state": authState({ account: false }),
    "POST /api/setup/account": { body: account },
  });
  render(<App />);
  await screen.findByRole("heading", { name: "1. Your account" });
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
  await screen.findByRole("heading", { name: "1. Your account" });
  fill("Setup code", "abcde-fghjk");
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Repeat the password", "a long synthetic passphrase");
  press("Continue");
  await screen.findByRole("heading", { name: "2. Second factor" });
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
    await screen.findByRole("heading", { name: "1. Your account" }),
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
  expect(next).toBeDisabled();
  fireEvent.click(screen.getByLabelText("I have saved these codes"));
  expect(next).toBeEnabled();
  fireEvent.click(next);
  expect(
    await screen.findByRole("heading", { name: "4. Docker host" }),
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
    await screen.findByRole("heading", { name: "4. Docker host" }),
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

test("the owner chooses whether to watch the Docker host, then finishes", async () => {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": [
      authState({ signed_in: true, setup_complete: false }),
      authState({ signed_in: true, setup_complete: true }),
    ],
    "GET /api/setup/docker": { body: docker },
    "POST /api/setup/docker": { body: { ...docker, watching: false } },
    "POST /api/setup/finish": { status: 204 },
  });
  render(<App />);
  await screen.findByRole("heading", { name: "4. Docker host" });
  await screen.findByText("Reachable");
  press("Don't watch it");
  expect(await screen.findByText("No")).toBeInTheDocument();
  expect(fetched.to("POST /api/setup/docker")[0]?.body).toEqual({
    watch: false,
  });
  press("Watch this Docker host");
  expect(fetched.to("POST /api/setup/docker")[1]?.body).toEqual({
    watch: true,
  });
  press("Finish");
  expect(
    await screen.findByRole("button", { name: "Account and security" }),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/setup/finish")).toHaveLength(1);
});

test("with no local Docker host the step says so and lets the owner finish", async () => {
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
  await screen.findByRole("heading", { name: "4. Docker host" });
  expect(
    await screen.findByText(/There is no local Docker host to watch/),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Watch this Docker host" }),
  ).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Finish" })).toBeEnabled();
});

test("later steps are listed as coming later and are not forms", async () => {
  stubApi({
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
    }),
    "GET /api/setup/docker": { body: docker },
  });
  render(<App />);
  const heading = await screen.findByRole("heading", { name: "Later steps" });
  const section = heading.parentElement;
  if (section === null) throw new Error("the heading has no section");
  const items = within(section).getAllByRole("listitem");
  expect(items.map((item) => item.textContent)).toEqual([
    "Home AssistantComing in a later version",
    "Model providerComing in a later version",
    "Volume and privacyComing in a later version",
    "NotificationsComing in a later version",
  ]);
  expect(within(section).queryAllByRole("textbox")).toHaveLength(0);
  expect(within(section).queryAllByRole("button")).toHaveLength(0);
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
  expect(container.querySelector("b")).toBeNull();
});
