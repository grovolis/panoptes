import { render, screen } from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { App } from "../app";
import { authState, fill, healthy, press, stubApi } from "../test-helpers";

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
