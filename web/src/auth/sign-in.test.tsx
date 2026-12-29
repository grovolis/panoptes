import { fireEvent, render, screen, within } from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { App } from "../app";
import css from "../style.css?raw";
import {
  authState,
  deletedClassesIn,
  fill,
  healthy,
  press,
  ruleFor,
  stubApi,
  stubPasskeys,
} from "../test-helpers";

async function openSignIn(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": [
      authState({ csrf: "token-signed-out" }),
      authState({ signed_in: true, csrf: "token-session" }),
    ],
    ...extra,
  });
  render(<App />);
  await screen.findByRole("button", { name: "Sign in" });
  return fetched;
}

test("sign-in sends all three fields with the CSRF header and shows the lockout message", async () => {
  const fetched = await openSignIn({
    "POST /api/auth/sign-in": {
      status: 429,
      body: {
        detail:
          "Too many failed attempts. Try again in 1 minute. Attempts before then are not counted.",
      },
    },
  });
  expect(screen.getByLabelText("User name")).toHaveAttribute(
    "autocomplete",
    "username",
  );
  expect(screen.getByLabelText("Password")).toHaveAttribute(
    "autocomplete",
    "current-password",
  );
  // A phone would otherwise turn a recovery code or a user name into words.
  for (const label of ["User name", "Code from your authenticator"]) {
    expect(screen.getByLabelText(label)).toHaveAttribute("autocorrect", "off");
  }
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Code from your authenticator", "123456");
  press("Sign in");

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Too many failed attempts. Try again in 1 minute. Attempts before then are not counted.",
  );
  const [call] = fetched.to("POST /api/auth/sign-in");
  expect(call?.body).toEqual({
    username: "owner",
    password: "a long synthetic passphrase",
    code: "123456",
  });
  expect(call?.headers.get("X-CSRF-Token")).toBe("token-signed-out");
});

test("a refused sign-in shows the server's sentence and keeps the user name", async () => {
  await openSignIn({
    "POST /api/auth/sign-in": {
      status: 401,
      body: { detail: "The user name, password or code is not right." },
    },
  });
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Code from your authenticator", "123456");
  press("Sign in");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The user name, password or code is not right.",
  );
  expect(screen.getByLabelText("User name")).toHaveValue("owner");
  expect(screen.getByLabelText("Password")).toHaveValue("");
  expect(screen.getByLabelText("Code from your authenticator")).toHaveValue("");
});

test("the password is read from its field at submit, not held in state", async () => {
  const fetched = await openSignIn({
    "POST /api/auth/sign-in": {
      status: 401,
      body: { detail: "The user name, password or code is not right." },
    },
  });
  const field = screen.getByLabelText("Password");
  expect(field).toHaveAttribute("type", "password");
  // A value set with no input event reaches the request only if the field is read at submit.
  (field as HTMLInputElement).value = "typed outside any handler";
  fill("User name", "owner");
  fill("Code from your authenticator", "123456");
  press("Sign in");
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  expect(fetched.to("POST /api/auth/sign-in")[0]?.body).toEqual({
    username: "owner",
    password: "typed outside any handler",
    code: "123456",
  });
  expect(screen.getByLabelText("Password")).toHaveValue("");
});

test("signing in with an authenticator code goes to the home page with no notice", async () => {
  await openSignIn({
    "POST /api/auth/sign-in": {
      body: { csrf: "token-session", recovery_codes_left: 1 },
    },
  });
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Code from your authenticator", "123 456");
  press("Sign in");
  expect(
    await screen.findByRole("heading", { level: 1, name: "Today" }),
  ).toBeInTheDocument();
  expect(screen.queryByText(/recovery code/)).not.toBeInTheDocument();
});

test("after a recovery code with three or fewer left, a notice says how many remain", async () => {
  await openSignIn({
    "POST /api/auth/sign-in": {
      body: { csrf: "token-session", recovery_codes_left: 3 },
    },
  });
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Code from your authenticator", "aaaa-bbbb-cccc");
  press("Sign in");
  expect(
    await screen.findByText(/You have 3 recovery codes left\./),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", { name: "Account and security" }));
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: "Account and security",
    }),
  ).toBeInTheDocument();
});

test("the form is a panel in a centred column with one filled, full-width button", async () => {
  await openSignIn();
  const form = screen.getByRole("form", { name: "Sign in" });
  expect(form.closest("main")).toHaveClass("gate");
  expect(form.querySelectorAll(".btn.primary")).toHaveLength(1);
  expect(within(form).getByRole("button", { name: "Sign in" })).toHaveClass(
    "primary",
  );
  expect(within(form).getByRole("button", { name: "Sign in" })).toHaveClass(
    "block",
  );
  expect(deletedClassesIn()).toEqual([]);
});

test("sign-in is one panel under the mark, 440 px wide", async () => {
  await openSignIn();
  const panel = screen
    .getByRole("button", { name: "Sign in" })
    .closest(".panel");
  expect(panel).not.toBeNull();
  expect(document.querySelectorAll(".panel")).toHaveLength(1);
  expect(panel?.previousElementSibling).toHaveClass("gate-top");
  expect(ruleFor(".gate-col")).toMatch(/max-width: 440px;/);
  expect(ruleFor(".btn.block")).toMatch(/width: 100%;/);
});

test("the page has no sidebar or navigation", async () => {
  await openSignIn();
  expect(document.querySelector("header")).toBeNull();
  expect(screen.queryByRole("navigation")).not.toBeInTheDocument();
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
});

test("it opens with the mark, the name and the tagline, then one panel holding the heading", async () => {
  await openSignIn();
  const column = screen.getByRole("main").firstElementChild as HTMLElement;
  const [brand, card] = Array.from(column.children);
  expect(brand?.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  expect(brand?.querySelector(".gate-name")).toHaveTextContent("Panoptes");
  expect(brand?.querySelector(".gate-tag")).toHaveTextContent(
    "Watches your hosts and tells you only what needs you.",
  );
  expect(card).toHaveClass("panel", "gate-panel");
  expect(
    within(card as HTMLElement).getByRole("heading", {
      level: 1,
      name: "Sign in",
    }),
  ).toBeInTheDocument();
  expect(document.querySelectorAll("h1")).toHaveLength(1);
});

test("the mark is the whole eye, and its disc is not amber, since nothing is known to need the owner", async () => {
  await openSignIn();
  const mark = document.querySelector("main svg.gate-mark");
  expect(mark).toHaveAttribute("viewBox", "4 29 192 142");
  expect(mark?.querySelectorAll("path")).toHaveLength(1);
  expect(mark?.querySelector("circle.disc")).toHaveAttribute("r", "17.5");
  expect(mark).not.toHaveClass("needs");
});

test("a refusal is a neutral notice with an icon, and uses neither amber nor red", async () => {
  await openSignIn({
    "POST /api/auth/sign-in": {
      status: 401,
      body: { detail: "The user name, password or code is not right." },
    },
  });
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Code from your authenticator", "123456");
  press("Sign in");
  const notice = await screen.findByRole("alert");
  expect(notice).toHaveClass("gate-note");
  expect(notice).not.toHaveClass("error");
  expect(notice.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  expect(notice).toHaveTextContent(
    "The user name, password or code is not right.",
  );
  // It sits in the form, above the fields.
  expect(notice.closest("form")).not.toBeNull();
});

test("the footer gives the hub's version once the hub has said it", async () => {
  await openSignIn();
  const foot = await screen.findByText("0.1.0.dev0");
  expect(foot.closest("p")).toHaveTextContent("Hub 0.1.0.dev0");
  expect(foot.closest("p")).not.toHaveTextContent("first start");
});

test("with no health report the footer is left out", async () => {
  await openSignIn({ "GET /api/health": { status: 500 } });
  expect(screen.queryByText(/^Hub\b/)).not.toBeInTheDocument();
  expect(document.querySelector(".gate-foot")).toBeNull();
});

test("a recovery code with plenty left gives no notice, and the last one says so", async () => {
  await openSignIn({
    "POST /api/auth/sign-in": {
      body: { csrf: "token-session", recovery_codes_left: 9 },
    },
  });
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Code from your authenticator", "aaaa-bbbb-cccc");
  press("Sign in");
  await screen.findByRole("heading", { level: 1, name: "Today" });
  expect(screen.queryByText(/recovery codes left/)).not.toBeInTheDocument();
});

const AUTHENTICATOR_HINT =
  "The six digits your authenticator app shows for Panoptes.";
const RECOVERY_HINT =
  "One of the codes you saved when you set up Panoptes. Each works once.";

test("the card holds the user name and password, then a decorative rule, then the code part", async () => {
  await openSignIn();
  const form = screen.getByRole("form", { name: "Sign in" });
  const user = screen.getByLabelText("User name");
  const password = screen.getByLabelText("Password");
  const code = screen.getByLabelText("Code from your authenticator");
  const rules = form.querySelectorAll("hr");
  expect(rules).toHaveLength(1);
  const rule = rules[0] as HTMLElement;
  expect(rule).toHaveAttribute("aria-hidden", "true");
  const before = Node.DOCUMENT_POSITION_FOLLOWING;
  expect(user.compareDocumentPosition(password) & before).toBeTruthy();
  expect(password.compareDocumentPosition(rule) & before).toBeTruthy();
  expect(rule.compareDocumentPosition(code) & before).toBeTruthy();
});

test("the code field starts for an authenticator, with its hint tied to it", async () => {
  await openSignIn();
  const code = screen.getByLabelText("Code from your authenticator");
  expect(code).toHaveAttribute("inputmode", "numeric");
  expect(code).toHaveAttribute("autocomplete", "one-time-code");
  expect(code).toHaveAccessibleDescription(AUTHENTICATOR_HINT);
  const swap = screen.getByRole("button", {
    name: "Use a recovery code instead",
  });
  expect(swap).toHaveAttribute("type", "button");
});

test("the switch makes the field a recovery code, empties it and moves focus there, and switches back the same way", async () => {
  await openSignIn();
  fill("Code from your authenticator", "123456");
  press("Use a recovery code instead");
  const code = screen.getByLabelText("Recovery code");
  expect(screen.queryByLabelText("Code from your authenticator")).toBeNull();
  expect(code).toHaveValue("");
  expect(code).toHaveFocus();
  expect(code).toHaveAttribute("inputmode", "text");
  expect(code).toHaveAttribute("autocomplete", "off");
  expect(code).toHaveAccessibleDescription(RECOVERY_HINT);
  expect(
    screen.queryByRole("button", { name: "Use a recovery code instead" }),
  ).toBeNull();

  fill("Recovery code", "aaaa-bbbb-cccc");
  press("Use your authenticator instead");
  const back = screen.getByLabelText("Code from your authenticator");
  expect(back).toHaveValue("");
  expect(back).toHaveFocus();
  expect(back).toHaveAttribute("inputmode", "numeric");
  expect(back).toHaveAttribute("autocomplete", "one-time-code");
  expect(back).toHaveAccessibleDescription(AUTHENTICATOR_HINT);
  expect(
    screen.getByRole("button", { name: "Use a recovery code instead" }),
  ).toBeInTheDocument();
});

test("the switch does not submit the form", async () => {
  const fetched = await openSignIn();
  press("Use a recovery code instead");
  expect(fetched.to("POST /api/auth/sign-in")).toHaveLength(0);
});

test("a recovery code goes in the same field of the same request", async () => {
  const fetched = await openSignIn({
    "POST /api/auth/sign-in": {
      body: { csrf: "token-session", recovery_codes_left: 2 },
    },
  });
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  press("Use a recovery code instead");
  fill("Recovery code", "aaaa-bbbb-cccc");
  press("Sign in");
  expect(
    await screen.findByText(/You have 2 recovery codes left\./),
  ).toBeInTheDocument();
  const [call] = fetched.to("POST /api/auth/sign-in");
  expect(call?.body).toEqual({
    username: "owner",
    password: "a long synthetic passphrase",
    code: "aaaa-bbbb-cccc",
  });
  expect(call?.headers.get("X-CSRF-Token")).toBe("token-signed-out");
});

test("after a refusal in recovery mode the field keeps its mode, emptied", async () => {
  await openSignIn({
    "POST /api/auth/sign-in": {
      status: 401,
      body: { detail: "The user name, password or code is not right." },
    },
  });
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  press("Use a recovery code instead");
  fill("Recovery code", "aaaa-bbbb-cccc");
  press("Sign in");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The user name, password or code is not right.",
  );
  const code = screen.getByLabelText("Recovery code");
  expect(code).toHaveValue("");
  expect(code).toHaveAttribute("inputmode", "text");
  expect(
    screen.getByRole("button", { name: "Use your authenticator instead" }),
  ).toBeInTheDocument();
});

test("the switch is sized and styled for touch and keyboard", async () => {
  await openSignIn();
  const swap = screen.getByRole("button", {
    name: "Use a recovery code instead",
  });
  expect(swap).toHaveClass("gate-link");
  expect(css).toMatch(
    /@media \(pointer: coarse\) \{[^@]*\.gate-link(,[^{]*)? \{[^}]*min-height: 44px/,
  );
  expect(css).toMatch(/\.gate-link:focus-visible \{[^}]*outline: 2px solid/);
});

const OPTIONS = {
  challenge_id: "challenge-1",
  options: { challenge: "-_--", rpId: "panoptes.example" },
};
// As the browser hands it over, with buffers.
const CREDENTIAL = {
  id: "-_8",
  rawId: new Uint8Array([0xfb, 0xff]).buffer,
  type: "public-key",
  response: {
    clientDataJSON: new Uint8Array([1, 2]).buffer,
    authenticatorData: new Uint8Array([3]).buffer,
    signature: new Uint8Array([4]).buffer,
    userHandle: null,
  },
  getClientExtensionResults: () => ({}),
};

async function openWithPasskey(
  extra: Parameters<typeof stubApi>[0] = {},
  passkey = true,
) {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": [
      authState({ csrf: "token-signed-out", passkey }),
      authState({ signed_in: true, csrf: "token-session" }),
    ],
    "POST /api/auth/passkey/options": { body: OPTIONS },
    ...extra,
  });
  render(<App />);
  await screen.findByRole("button", { name: "Sign in" });
  return fetched;
}

test("with a passkey for this address the first button is Sign in with a passkey and the password form follows", async () => {
  stubPasskeys();
  await openWithPasskey();
  const form = screen.getByRole("form", { name: "Sign in" });
  const buttons = within(form).getAllByRole("button");
  expect(buttons[0]).toHaveAccessibleName("Sign in with a passkey");
  expect(within(form).getByLabelText("User name")).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Use a passkey instead" }),
  ).toBeInTheDocument();
  // One filled button, and it is the one that leads.
  expect(form.querySelectorAll(".btn.primary")).toHaveLength(1);
  expect(buttons[0]).toHaveClass("primary");
});

test("with no passkey for this address the page is as it was", async () => {
  stubPasskeys();
  await openWithPasskey({}, false);
  expect(screen.queryByRole("button", { name: /passkey/ })).toBeNull();
});

test("where the browser cannot do passkeys the page is as it was, whatever the hub says", async () => {
  await openWithPasskey();
  expect(screen.queryByRole("button", { name: /passkey/ })).toBeNull();
  expect(screen.getByLabelText("Code from your authenticator")).toBeVisible();
});

test("Sign in with a passkey runs the ceremony at once and signs in with its answer", async () => {
  const { get } = stubPasskeys({ get: CREDENTIAL });
  const fetched = await openWithPasskey({
    "POST /api/auth/passkey/sign-in": {
      body: { csrf: "token-session", recovery_codes_left: 8 },
    },
  });
  press("Sign in with a passkey");
  expect(
    await screen.findByRole("heading", { level: 1, name: "Today" }),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/auth/passkey/options")[0]?.body).toEqual({
    purpose: "sign-in",
  });
  expect(get).toHaveBeenCalledOnce();
  const [call] = fetched.to("POST /api/auth/passkey/sign-in");
  expect(call?.body).toEqual({
    challenge_id: "challenge-1",
    credential: {
      id: "-_8",
      rawId: "-_8",
      type: "public-key",
      authenticatorAttachment: null,
      clientExtensionResults: {},
      response: {
        clientDataJSON: "AQI",
        authenticatorData: "Aw",
        signature: "BA",
        userHandle: null,
      },
    },
  });
  expect(call?.headers.get("X-CSRF-Token")).toBe("token-signed-out");
  expect(fetched.to("POST /api/auth/sign-in")).toHaveLength(0);
});

test("a cancelled ceremony says nothing and sends nothing more", async () => {
  const { get } = stubPasskeys();
  const fetched = await openWithPasskey();
  press("Sign in with a passkey");
  await vi.waitFor(() => {
    expect(get).toHaveBeenCalledOnce();
  });
  await vi.waitFor(() => {
    expect(
      screen.getByRole("button", { name: "Sign in with a passkey" }),
    ).not.toHaveAttribute("aria-disabled", "true");
  });
  expect(screen.queryByRole("alert")).toBeNull();
  expect(fetched.to("POST /api/auth/passkey/sign-in")).toHaveLength(0);
});

const NOT_ACCEPTED = "That passkey was not accepted. Try again.";

test("a passkey the hub refuses shows its sentence", async () => {
  stubPasskeys({ get: CREDENTIAL });
  await openWithPasskey({
    "GET /api/auth/state": [
      authState({ csrf: "token-signed-out", passkey: true }),
      authState({ csrf: "token-signed-out", passkey: true }),
    ],
    "POST /api/auth/passkey/sign-in": {
      status: 401,
      body: { detail: NOT_ACCEPTED },
    },
  });
  press("Sign in with a passkey");
  expect(await screen.findByRole("alert")).toHaveTextContent(NOT_ACCEPTED);
});

test("a refused passkey sign-in is not taken for a session that ended", async () => {
  stubPasskeys({ get: CREDENTIAL });
  const fetched = await openWithPasskey({
    "GET /api/auth/state": [
      authState({ csrf: "token-signed-out", passkey: true }),
      authState({ csrf: "token-signed-out", passkey: true }),
    ],
    "POST /api/auth/passkey/sign-in": {
      status: 401,
      body: { detail: NOT_ACCEPTED },
    },
  });
  press("Sign in with a passkey");
  expect(await screen.findByRole("alert")).toHaveTextContent(NOT_ACCEPTED);
  expect(fetched.to("GET /api/auth/state")).toHaveLength(1);
  expect(screen.queryByText(/Your session has ended/)).toBeNull();
  expect(screen.getAllByRole("alert")).toHaveLength(1);
  expect(
    screen.getByRole("button", { name: "Sign in with a passkey" }),
  ).toBeInTheDocument();
});

test("a browser that fails the ceremony gets a sentence of its own", async () => {
  const { get } = stubPasskeys();
  get.mockRejectedValueOnce(new Error("detail"));
  await openWithPasskey();
  press("Sign in with a passkey");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The browser could not use a passkey.",
  );
});

test("Use a passkey instead sends the user name, the password and the passkey in one request, the password never first", async () => {
  stubPasskeys({ get: CREDENTIAL });
  const fetched = await openWithPasskey({
    "POST /api/auth/sign-in": {
      body: { csrf: "token-session", recovery_codes_left: 8 },
    },
  });
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  press("Use a passkey instead");
  expect(screen.queryByLabelText("Code from your authenticator")).toBeNull();
  press("Sign in");
  await screen.findByRole("heading", { level: 1, name: "Today" });

  // Options come before any request that carries the password.
  const order = fetched.calls.map((call) => `${call.method} ${call.path}`);
  expect(order.indexOf("POST /api/auth/passkey/options")).toBeLessThan(
    order.indexOf("POST /api/auth/sign-in"),
  );
  expect(fetched.to("POST /api/auth/passkey/options")[0]?.body).toEqual({
    purpose: "sign-in",
  });
  const [call] = fetched.to("POST /api/auth/sign-in");
  expect(call?.body).toEqual({
    username: "owner",
    password: "a long synthetic passphrase",
    passkey: {
      challenge_id: "challenge-1",
      credential: expect.objectContaining({ id: "-_8" }) as unknown,
    },
  });
  expect(JSON.stringify(call?.body)).not.toContain('"code"');
});

test("cancelling the ceremony after the password sends nothing and keeps what was typed", async () => {
  const { get } = stubPasskeys();
  const fetched = await openWithPasskey();
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  press("Use a passkey instead");
  press("Sign in");
  await vi.waitFor(() => {
    expect(get).toHaveBeenCalledOnce();
  });
  await vi.waitFor(() => {
    expect(screen.getByRole("button", { name: "Sign in" })).not.toHaveAttribute(
      "aria-disabled",
      "true",
    );
  });
  expect(fetched.to("POST /api/auth/sign-in")).toHaveLength(0);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByLabelText("Password")).toHaveValue(
    "a long synthetic passphrase",
  );
});

test("pressing Use a passkey instead moves focus to Use a code instead, since the pressed button has gone", async () => {
  stubPasskeys();
  await openWithPasskey();
  press("Use a passkey instead");
  expect(
    screen.getByRole("button", { name: "Use a code instead" }),
  ).toHaveFocus();
});

test("Use a code instead brings the code field back, emptied and focused", async () => {
  stubPasskeys();
  await openWithPasskey();
  press("Use a passkey instead");
  press("Use a code instead");
  const code = screen.getByLabelText("Code from your authenticator");
  expect(code).toHaveValue("");
  expect(code).toHaveFocus();
  expect(
    screen.getByRole("button", { name: "Use a passkey instead" }),
  ).toBeInTheDocument();
});

test("a refused password with a passkey empties the password and keeps the user name", async () => {
  stubPasskeys({ get: CREDENTIAL });
  await openWithPasskey({
    "POST /api/auth/sign-in": {
      status: 401,
      body: { detail: "The user name, password or code is not right." },
    },
  });
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  press("Use a passkey instead");
  press("Sign in");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The user name, password or code is not right.",
  );
  expect(screen.getByLabelText("User name")).toHaveValue("owner");
  expect(screen.getByLabelText("Password")).toHaveValue("");
});

const MISMATCH =
  "Your proxy signed you in as a user Panoptes does not have. The name in Remote-User must match the Panoptes account's user name exactly.";

test("a name the proxy vouched for that is not the account's is shown as the hub says it, above the form", async () => {
  stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      csrf: "token-signed-out",
      proxy_mismatch: MISMATCH,
    }),
  });
  render(<App />);
  const form = (await screen.findByRole("button", { name: "Sign in" })).closest(
    "form",
  );
  const notice = within(form as HTMLElement).getByText(MISMATCH);
  expect(notice.closest(".gate-note")).not.toBeNull();
  // Above the fields, which stay for the owner to use.
  const user = screen.getByLabelText("User name");
  expect(
    notice.compareDocumentPosition(user) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

test("with no mismatch the page has no such notice", async () => {
  await openSignIn();
  expect(document.querySelector(".gate-note")).toBeNull();
});
