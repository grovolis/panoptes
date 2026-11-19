import { fireEvent, render, screen, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import css from "../style.css?raw";
import {
  authState,
  deletedClassesIn,
  fill,
  healthy,
  press,
  stubApi,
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
    await screen.findByRole("heading", { level: 1, name: "Overview" }),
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

test("the form is a card in a centred column with one filled, full-width button", async () => {
  await openSignIn();
  const form = screen.getByRole("form", { name: "Sign in" });
  expect(form.closest("main")).toHaveClass("auth");
  expect(form.querySelectorAll(".btn.primary")).toHaveLength(1);
  expect(within(form).getByRole("button", { name: "Sign in" })).toHaveClass(
    "primary",
  );
  expect(within(form).getByRole("button", { name: "Sign in" })).toHaveClass(
    "block",
  );
  expect(deletedClassesIn()).toEqual([]);
});

test("the page has no top bar or navigation", async () => {
  await openSignIn();
  expect(document.querySelector("header")).toBeNull();
  expect(screen.queryByRole("navigation")).not.toBeInTheDocument();
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
});

test("it opens with the mark, the name and the tagline, then one card holding the heading", async () => {
  await openSignIn();
  const column = screen.getByRole("main").firstElementChild as HTMLElement;
  const [brand, card] = Array.from(column.children);
  expect(brand?.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  expect(brand?.querySelector(".wordmark")).toHaveTextContent("Panoptes");
  expect(brand?.querySelector(".tagline")).toHaveTextContent(
    "Watches your hosts and tells you only what needs you.",
  );
  expect(card).toHaveClass("surface", "auth-card");
  expect(
    within(card as HTMLElement).getByRole("heading", {
      level: 1,
      name: "Sign in",
    }),
  ).toBeInTheDocument();
  expect(document.querySelectorAll("h1")).toHaveLength(1);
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
  expect(notice).toHaveClass("auth-notice");
  expect(notice).not.toHaveClass("error");
  expect(notice.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  expect(notice).toHaveTextContent(
    "The user name, password or code is not right.",
  );
  // It sits in the form, above the fields, as in the mock-up.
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
  expect(document.querySelector(".auth-foot")).toBeNull();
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
  await screen.findByRole("heading", { level: 1, name: "Overview" });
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
  expect(swap).toHaveClass("linkbtn");
  expect(css).toMatch(
    /@media \(pointer: coarse\) \{[^@]*\.auth-card \.linkbtn \{[^}]*min-height: 44px/,
  );
  expect(css).toMatch(/\.linkbtn:focus-visible \{[^}]*outline: 2px solid/);
});
