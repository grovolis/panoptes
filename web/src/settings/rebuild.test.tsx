import { fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";

import { App } from "../app";
import { SETTINGS } from "../pages";
import {
  authState,
  fill,
  healthy,
  press,
  stubApi,
  stubPasskeys,
} from "../test-helpers";
import { PAGES } from "./index";

const FILE = "# Panoptes configuration, exported 2026-11-30.\nformat: 1\n";
const EXPORTED = {
  text: FILE,
  headers: {
    "Content-Disposition":
      'attachment; filename="panoptes-config-2026-11-30.yaml"',
  },
};
const FACTOR = "Code from your authenticator or a recovery code";

// Loading a page's code needs the real URL, which these tests stand in for.
beforeAll(async () => {
  await SETTINGS.load();
});

let saved: { blob: Blob; name: string }[] = [];
let revoked: string[] = [];

beforeEach(() => {
  saved = [];
  revoked = [];
  let last: Blob | null = null;
  vi.stubGlobal("URL", {
    createObjectURL: vi.fn((blob: Blob) => {
      last = blob;
      return "blob:panoptes-test";
    }),
    revokeObjectURL: vi.fn((href: string) => {
      revoked.push(href);
    }),
  });
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    saved.push({ blob: last as unknown as Blob, name: this.download });
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

function session(via: "password" | "proxy", passkey = false) {
  return {
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      signed_in: true,
      csrf: "token-session",
      via,
      passkey,
    }),
  };
}

async function openPage(routes: Parameters<typeof stubApi>[0]) {
  const api = stubApi({
    "GET /api/settings/pipeline": { body: { values: {} } },
    ...routes,
  });
  window.history.replaceState(null, "", "/settings/rebuild");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Rebuild" });
  return api;
}

test("listed in PAGES, after Diagnostics, in the hub's own group", () => {
  const titles = PAGES.map((page) => page.title);
  expect(titles.indexOf("Rebuild")).toBe(titles.indexOf("Diagnostics") + 1);
  expect(PAGES.find((page) => page.title === "Rebuild")).toEqual({
    title: "Rebuild",
    href: "/settings/rebuild",
    sentence: "Export this hub's configuration, to set up a new hub from it.",
    group: "The hub",
  });
});

test("says what the file holds and what it does not", async () => {
  await openPage({ ...session("password") });
  expect(
    screen.getByText(
      "The file holds your settings, hosts, channels, pins and ignore rules. It holds no password, key, token or channel address, and none of the history: issues, logs, digests and spending stay here.",
    ),
  ).toBeInTheDocument();
});

test("exports on a password session without asking", async () => {
  const fetched = await openPage({
    ...session("password"),
    "POST /api/settings/export": EXPORTED,
  });
  expect(screen.queryByLabelText(FACTOR)).toBeNull();
  press("Export");
  await screen.findByText("Saved as panoptes-config-2026-11-30.yaml.");
  const sent = fetched.to("POST /api/settings/export");
  expect(sent).toHaveLength(1);
  expect(sent[0]?.headers.get("X-CSRF-Token")).toBe("token-session");
  expect(saved).toHaveLength(1);
  expect(saved[0]?.name).toBe("panoptes-config-2026-11-30.yaml");
  expect(await saved[0]?.blob.text()).toBe(FILE);
});

test("the file's address is let go only after the download has started", async () => {
  await openPage({
    ...session("password"),
    "POST /api/settings/export": EXPORTED,
  });
  press("Export");
  await screen.findByText("Saved as panoptes-config-2026-11-30.yaml.");
  // Some browsers cancel a download whose address is revoked in the same task as its click.
  await waitFor(() => {
    expect(revoked).toContain("blob:panoptes-test");
  });
});

test("asks for a code on a proxy session and empties the field", async () => {
  const fetched = await openPage({
    ...session("proxy"),
    "POST /api/settings/export": EXPORTED,
  });
  const code = screen.getByLabelText(FACTOR);
  expect(code).toHaveAttribute("type", "password");
  fill(FACTOR, "123456");
  press("Export");
  await screen.findByText("Saved as panoptes-config-2026-11-30.yaml.");
  expect(fetched.to("POST /api/settings/export")[0]?.body).toEqual({
    code: "123456",
  });
  expect(code).toHaveValue("");
  expect(document.body.textContent).not.toContain("123456");
});

test("a proxy session can use a passkey in place of the code", async () => {
  const { get } = stubPasskeys({
    get: {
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
    },
  });
  const fetched = await openPage({
    ...session("proxy", true),
    "POST /api/auth/passkey/options": {
      body: {
        challenge_id: "challenge-5",
        options: { challenge: "-_--", rpId: "panoptes.example" },
      },
    },
    "POST /api/settings/export": EXPORTED,
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Use a passkey instead" }),
  );
  press("Export");
  await screen.findByText("Saved as panoptes-config-2026-11-30.yaml.");
  expect(get).toHaveBeenCalledOnce();
  expect(fetched.to("POST /api/auth/passkey/options")[0]?.body).toEqual({
    purpose: "confirm",
  });
  expect(fetched.to("POST /api/settings/export")[0]?.body).toEqual({
    passkey: {
      challenge_id: "challenge-5",
      credential: expect.objectContaining({ id: "-_8" }) as unknown,
    },
  });
});

test("shows the hub's sentence on refusal and saves nothing", async () => {
  await openPage({
    ...session("password"),
    "POST /api/settings/export": {
      status: 409,
      body: {
        detail: "Two hosts are called Garden. Rename one before exporting.",
      },
    },
  });
  press("Export");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Two hosts are called Garden. Rename one before exporting.",
  );
  expect(saved).toHaveLength(0);
});

test("a wrong code on a proxy session shows the hub's sentence", async () => {
  await openPage({
    ...session("proxy"),
    "POST /api/settings/export": {
      status: 403,
      body: { detail: "The code or passkey is not right." },
    },
  });
  fill(FACTOR, "000000");
  press("Export");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The code or passkey is not right.",
  );
  expect(saved).toHaveLength(0);
});
