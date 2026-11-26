import { fireEvent, render, screen, within } from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { App } from "../app";
import {
  authState,
  fill,
  healthy,
  press,
  stubApi,
  stubPasskeys,
} from "../test-helpers";
import { PROXY_SIGN_OUT } from "./account";

async function openAccount(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      signed_in: true,
      csrf: "token-session",
    }),
    "GET /api/account/passkeys": { body: { passkeys: [], possible: false } },
    ...extra,
  });
  window.history.replaceState(null, "", "/settings/account");
  render(<App />);
  await screen.findByRole("heading", {
    level: 1,
    name: "Account and security",
  });
  return fetched;
}

test("changing the password sends both passwords and says the other sessions ended", async () => {
  const fetched = await openAccount({
    "POST /api/account/password": { status: 204 },
  });
  expect(screen.getByLabelText("Current password")).toHaveAttribute(
    "autocomplete",
    "current-password",
  );
  expect(screen.getByLabelText("New password")).toHaveAttribute(
    "autocomplete",
    "new-password",
  );
  expect(screen.getByLabelText("Repeat the new password")).toHaveAttribute(
    "autocomplete",
    "new-password",
  );
  fill("Current password", "the old synthetic passphrase");
  fill("New password", "the new synthetic passphrase");
  fill("Repeat the new password", "the new synthetic passphrase");
  press("Change password");
  expect(
    await screen.findByText(/Your password has been changed/),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/account/password")[0]?.body).toEqual({
    current_password: "the old synthetic passphrase",
    new_password: "the new synthetic passphrase",
  });
  expect(screen.getByLabelText("Current password")).toHaveValue("");
  expect(screen.getByLabelText("New password")).toHaveValue("");
  expect(screen.getByLabelText("Repeat the new password")).toHaveValue("");
});

test("a refused password change shows the server's sentence", async () => {
  await openAccount({
    "POST /api/account/password": {
      status: 403,
      body: { detail: "The current password is not right." },
    },
  });
  fill("Current password", "the old synthetic passphrase");
  fill("New password", "the new synthetic passphrase");
  fill("Repeat the new password", "the new synthetic passphrase");
  press("Change password");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The current password is not right.",
  );
});

test("two new passwords that differ are refused before anything is sent", async () => {
  const fetched = await openAccount({
    "POST /api/account/password": { status: 204 },
  });
  fill("Current password", "the old synthetic passphrase");
  fill("New password", "the new synthetic passphrase");
  fill("Repeat the new password", "the new synthetic passphrase!");
  press("Change password");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The two passwords differ.",
  );
  expect(fetched.to("POST /api/account/password")).toHaveLength(0);
});

test("new recovery codes need the password and are shown with copy and download", async () => {
  const fetched = await openAccount({
    "POST /api/account/recovery-codes": {
      body: { recovery_codes: ["aaaa-bbbb-cccc", "dddd-eeee-ffff"] },
    },
  });
  fill("Password", "a long synthetic passphrase");
  press("Make new recovery codes");
  expect(await screen.findByText("aaaa-bbbb-cccc")).toBeInTheDocument();
  expect(screen.getByText("dddd-eeee-ffff")).toBeInTheDocument();
  expect(fetched.to("POST /api/account/recovery-codes")[0]?.body).toEqual({
    password: "a long synthetic passphrase",
  });
  expect(screen.getByText(/earlier codes no longer work/)).toBeInTheDocument();
  const write = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText: write } });
  press("Copy codes");
  expect(write).toHaveBeenCalledWith("aaaa-bbbb-cccc\ndddd-eeee-ffff");
  expect(screen.getByLabelText("Password")).toHaveValue("");
});

const ASSERTED = {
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
const CONFIRM_OPTIONS = {
  challenge_id: "challenge-5",
  options: { challenge: "-_--", rpId: "panoptes.example" },
};

function viaProxy(passkey = false) {
  return {
    "GET /api/auth/state": authState({
      signed_in: true,
      csrf: "token-session",
      via: "proxy",
      passkey,
    }),
  };
}

test("on a password session Sign out and Sign out everywhere are both offered", async () => {
  await openAccount();
  expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Sign out everywhere" }),
  ).toBeInTheDocument();
  expect(screen.queryByText(PROXY_SIGN_OUT)).toBeNull();
});

test("on a proxy session there is no Sign out, and the page says where to sign out", async () => {
  expect(PROXY_SIGN_OUT).toBe(
    "You're signed in through your proxy. Sign out there to sign out of Panoptes.",
  );
  await openAccount(viaProxy());
  expect(screen.getByText(PROXY_SIGN_OUT)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
  expect(
    screen.getByRole("button", { name: "Sign out everywhere" }),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      /Signing out everywhere ends the sessions in other browsers\. This session stays, since your proxy signed you in\./,
    ),
  ).toBeInTheDocument();
});

test("Sign out everywhere on a proxy session says the others ended and stays signed in", async () => {
  const fetched = await openAccount({
    ...viaProxy(),
    "POST /api/auth/sign-out-everywhere": { status: 204 },
  });
  press("Sign out everywhere");
  expect(
    await screen.findByText("Every other session has been signed out."),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/auth/sign-out-everywhere")).toHaveLength(1);
  // The session was not ended, so the state is not read again.
  expect(fetched.to("GET /api/auth/state")).toHaveLength(1);
});

const FACTOR = "Code from your authenticator or a recovery code";

function panel(name: string) {
  return within(screen.getByRole("region", { name }));
}

function typeIn(where: ReturnType<typeof panel>, label: string, value: string) {
  fireEvent.input(where.getByLabelText(label), { target: { value } });
}

test("on a proxy session the password change asks for a code, not the current password", async () => {
  const fetched = await openAccount({
    ...viaProxy(),
    "POST /api/account/password": { status: 204 },
  });
  const form = panel("Change password");
  expect(form.queryByLabelText("Current password")).toBeNull();
  const code = form.getByLabelText(FACTOR);
  expect(code).toHaveAttribute("type", "password");
  typeIn(form, "New password", "the new synthetic passphrase");
  typeIn(form, "Repeat the new password", "the new synthetic passphrase");
  typeIn(form, FACTOR, "123456");
  fireEvent.click(form.getByRole("button", { name: "Change password" }));
  expect(
    await screen.findByText(/Your password has been changed/),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/account/password")[0]?.body).toEqual({
    new_password: "the new synthetic passphrase",
    code: "123456",
  });
  expect(code).toHaveValue("");
});

test("a wrong code on a proxy session's password change shows the hub's sentence", async () => {
  await openAccount({
    ...viaProxy(),
    "POST /api/account/password": {
      status: 403,
      body: { detail: "The code or passkey is not right." },
    },
  });
  const form = panel("Change password");
  typeIn(form, "New password", "the new synthetic passphrase");
  typeIn(form, "Repeat the new password", "the new synthetic passphrase");
  typeIn(form, FACTOR, "000000");
  fireEvent.click(form.getByRole("button", { name: "Change password" }));
  expect(await form.findByRole("alert")).toHaveTextContent(
    "The code or passkey is not right.",
  );
});

test("a proxy session's password change can use a passkey in place of the code", async () => {
  const { get } = stubPasskeys({ get: ASSERTED });
  const fetched = await openAccount({
    ...viaProxy(true),
    "POST /api/auth/passkey/options": { body: CONFIRM_OPTIONS },
    "POST /api/account/password": { status: 204 },
  });
  const form = panel("Change password");
  typeIn(form, "New password", "the new synthetic passphrase");
  typeIn(form, "Repeat the new password", "the new synthetic passphrase");
  fireEvent.click(form.getByRole("button", { name: "Use a passkey instead" }));
  expect(form.queryByLabelText(FACTOR)).toBeNull();
  fireEvent.click(form.getByRole("button", { name: "Change password" }));
  expect(
    await screen.findByText(/Your password has been changed/),
  ).toBeInTheDocument();
  expect(get).toHaveBeenCalledOnce();
  expect(fetched.to("POST /api/auth/passkey/options")[0]?.body).toEqual({
    purpose: "confirm",
  });
  expect(fetched.to("POST /api/account/password")[0]?.body).toEqual({
    new_password: "the new synthetic passphrase",
    passkey: {
      challenge_id: "challenge-5",
      credential: expect.objectContaining({ id: "-_8" }) as unknown,
    },
  });
});

test("a passkey is offered only where the hub has one for this address", async () => {
  stubPasskeys();
  await openAccount(viaProxy(false));
  expect(
    screen.queryByRole("button", { name: "Use a passkey instead" }),
  ).toBeNull();
});

test("on a password session nothing is offered in place of the password", async () => {
  stubPasskeys();
  await openAccount({
    "GET /api/auth/state": authState({
      signed_in: true,
      csrf: "token-session",
      via: "password",
      passkey: true,
    }),
  });
  expect(screen.queryByLabelText(FACTOR)).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Use a passkey instead" }),
  ).toBeNull();
});

test("new recovery codes on a proxy session take a code, not the password", async () => {
  const fetched = await openAccount({
    ...viaProxy(),
    "POST /api/account/recovery-codes": {
      body: { recovery_codes: ["aaaa-bbbb-cccc"] },
    },
  });
  const form = panel("New recovery codes");
  expect(form.queryByLabelText("Password")).toBeNull();
  typeIn(form, FACTOR, "654321");
  fireEvent.click(
    form.getByRole("button", { name: "Make new recovery codes" }),
  );
  expect(await screen.findByText("aaaa-bbbb-cccc")).toBeInTheDocument();
  expect(fetched.to("POST /api/account/recovery-codes")[0]?.body).toEqual({
    code: "654321",
  });
  expect(form.getByLabelText(FACTOR)).toHaveValue("");
});

test("new recovery codes on a proxy session can use a passkey", async () => {
  stubPasskeys({ get: ASSERTED });
  const fetched = await openAccount({
    ...viaProxy(true),
    "POST /api/auth/passkey/options": { body: CONFIRM_OPTIONS },
    "POST /api/account/recovery-codes": {
      body: { recovery_codes: ["aaaa-bbbb-cccc"] },
    },
  });
  const form = panel("New recovery codes");
  fireEvent.click(form.getByRole("button", { name: "Use a passkey instead" }));
  fireEvent.click(
    form.getByRole("button", { name: "Make new recovery codes" }),
  );
  expect(await screen.findByText("aaaa-bbbb-cccc")).toBeInTheDocument();
  expect(fetched.to("POST /api/account/recovery-codes")[0]?.body).toEqual({
    passkey: {
      challenge_id: "challenge-5",
      credential: expect.objectContaining({ id: "-_8" }) as unknown,
    },
  });
});
