import { fireEvent, render, screen, within } from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { App } from "../app";
import { keep } from "../kept";
import {
  authState,
  fill,
  healthy,
  stubApi,
  stubPasskeys,
  stubUserAgent,
} from "../test-helpers";
import { PASSKEYS_UNAVAILABLE } from "./passkeys";

const PHONE = {
  id: 1,
  name: "Phone",
  created_ms: new Date(2026, 10, 1, 9, 0).getTime(),
  last_used_ms: new Date(2026, 10, 20, 18, 30).getTime(),
  here: true,
};
const LAPTOP = {
  id: 2,
  name: "Laptop",
  created_ms: new Date(2026, 10, 2, 9, 0).getTime(),
  last_used_ms: null,
  here: true,
};
const ELSEWHERE = {
  id: 3,
  name: "Key made elsewhere",
  created_ms: new Date(2026, 9, 2, 9, 0).getTime(),
  last_used_ms: null,
  here: false,
};

const OPTIONS = {
  challenge_id: "challenge-9",
  options: { challenge: "-_--", rp: { id: "panoptes.example" } },
};

// As the browser hands it over.
const MADE = {
  id: "-_8",
  rawId: new Uint8Array([0xfb, 0xff]).buffer,
  type: "public-key",
  response: {
    clientDataJSON: new Uint8Array([1, 2]).buffer,
    attestationObject: new Uint8Array([3]).buffer,
  },
  getClientExtensionResults: () => ({}),
};
const MADE_JSON = {
  id: "-_8",
  rawId: "-_8",
  type: "public-key",
  authenticatorAttachment: null,
  clientExtensionResults: {},
  response: { clientDataJSON: "AQI", attestationObject: "Aw" },
};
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

async function openPanel(
  list: unknown[],
  extra: Parameters<typeof stubApi>[0] = {},
  possible = true,
) {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      signed_in: true,
      csrf: "token-session",
    }),
    "GET /api/account/passkeys": { body: { passkeys: list, possible } },
    ...extra,
  });
  window.history.replaceState(null, "", "/settings/account");
  render(<App />);
  const panel = await screen.findByRole("region", { name: "Passkeys" });
  await vi.waitFor(() => {
    expect(within(panel).queryByText("Reading your passkeys.")).toBeNull();
  });
  return { fetched, panel };
}

function button(panel: HTMLElement, name: string | RegExp) {
  return within(panel).getByRole("button", { name });
}

function click(panel: HTMLElement, name: string | RegExp) {
  fireEvent.click(button(panel, name));
}

function type(panel: HTMLElement, label: string, value: string) {
  fireEvent.input(within(panel).getByLabelText(label), { target: { value } });
}

test("it lists each passkey with when it was added and last used", async () => {
  const { panel } = await openPanel([PHONE, LAPTOP]);
  const rows = within(panel).getAllByRole("listitem");
  expect(rows).toHaveLength(2);
  expect(rows[0]).toHaveTextContent("Phone");
  expect(rows[0]).toHaveTextContent(/Added 1 Nov/);
  expect(rows[0]).toHaveTextContent(/Last used \d/);
  expect(rows[1]).toHaveTextContent("Laptop");
  expect(rows[1]).toHaveTextContent("Never used");
});

test("a passkey made at another address says it works only there", async () => {
  const { panel } = await openPanel([PHONE, ELSEWHERE]);
  const rows = within(panel).getAllByRole("listitem");
  expect(rows[0]).not.toHaveTextContent("Made at another address");
  expect(rows[1]).toHaveTextContent("Made at another address; it works there.");
});

test("with none, it says so and how the owner signs in", async () => {
  const { panel } = await openPanel([]);
  expect(within(panel).queryByRole("listitem")).toBeNull();
  expect(panel).toHaveTextContent(
    "No passkeys yet. You sign in with your password and a code.",
  );
});

test("where passkeys are not possible it gives the hub's sentence and no Add button", async () => {
  stubPasskeys();
  const { panel } = await openPanel([ELSEWHERE], {}, false);
  expect(PASSKEYS_UNAVAILABLE).toBe(
    "Passkeys need the hub served over HTTPS at a hostname, such as through a reverse proxy.",
  );
  expect(panel).toHaveTextContent(PASSKEYS_UNAVAILABLE);
  expect(
    within(panel).queryByRole("button", { name: "Add a passkey" }),
  ).toBeNull();
  // What is kept can still be renamed or removed.
  expect(button(panel, "Rename Key made elsewhere")).toBeInTheDocument();
});

test("a browser that cannot make passkeys offers no Add button and says so", async () => {
  const { panel } = await openPanel([]);
  expect(panel).toHaveTextContent("This browser cannot make passkeys.");
  expect(
    within(panel).queryByRole("button", { name: "Add a passkey" }),
  ).toBeNull();
});

test("a list that cannot be read shows the hub's sentence", async () => {
  stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({ signed_in: true }),
    "GET /api/account/passkeys": {
      status: 500,
      body: { detail: "The hub could not read its passkeys." },
    },
  });
  window.history.replaceState(null, "", "/settings/account");
  render(<App />);
  const panel = await screen.findByRole("region", { name: "Passkeys" });
  expect(await within(panel).findByRole("alert")).toHaveTextContent(
    "The hub could not read its passkeys.",
  );
});

test("Add asks for the password, runs the ceremony, then asks for a name", async () => {
  stubUserAgent("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)", 5);
  const { create } = stubPasskeys({ create: MADE });
  const added = {
    id: 9,
    name: "Work phone",
    created_ms: 1,
    last_used_ms: null,
    here: true,
  };
  const { fetched, panel } = await openPanel([PHONE], {
    "POST /api/account/passkeys/options": { body: OPTIONS },
    "POST /api/account/passkeys": { body: added },
  });
  click(panel, "Add a passkey");
  const password = within(panel).getByLabelText("Password");
  expect(password).toHaveAttribute("type", "password");
  fireEvent.input(password, {
    target: { value: "a long synthetic passphrase" },
  });
  click(panel, "Continue");

  const name = await within(panel).findByLabelText("Name");
  expect(fetched.to("POST /api/account/passkeys/options")[0]?.body).toEqual({
    password: "a long synthetic passphrase",
  });
  // The password is out of the page once it has gone.
  expect(within(panel).queryByLabelText("Password")).toBeNull();
  expect(create).toHaveBeenCalledOnce();
  expect(name).toHaveValue("iPhone");

  fireEvent.input(name, { target: { value: "Work phone" } });
  click(panel, "Save passkey");
  await within(panel).findByText("Work phone");
  expect(fetched.to("POST /api/account/passkeys")[0]?.body).toEqual({
    challenge_id: "challenge-9",
    credential: MADE_JSON,
    name: "Work phone",
  });
  expect(within(panel).getAllByRole("listitem")).toHaveLength(2);
  expect(within(panel).queryByLabelText("Name")).toBeNull();
});

test.each([
  ["Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", 0, "Mac"],
  // An iPad asks for the desktop site and says it is a Mac, with a screen to touch.
  ["Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", 5, "Passkey"],
  ["Mozilla/5.0 (X11; Linux x86_64)", 0, "Passkey"],
])(
  "the name offered for %s with %i touch points is %s",
  async (agent, touch, offered) => {
    stubUserAgent(agent, touch);
    stubPasskeys({ create: MADE });
    const { panel } = await openPanel([], {
      "POST /api/account/passkeys/options": { body: OPTIONS },
    });
    click(panel, "Add a passkey");
    type(panel, "Password", "a long synthetic passphrase");
    click(panel, "Continue");
    expect(await within(panel).findByLabelText("Name")).toHaveValue(offered);
  },
);

test("a cancelled ceremony adds nothing and says nothing", async () => {
  const { create } = stubPasskeys();
  const { fetched, panel } = await openPanel([], {
    "POST /api/account/passkeys/options": { body: OPTIONS },
  });
  click(panel, "Add a passkey");
  type(panel, "Password", "a long synthetic passphrase");
  click(panel, "Continue");
  await vi.waitFor(() => {
    expect(create).toHaveBeenCalledOnce();
  });
  await vi.waitFor(() => {
    expect(button(panel, "Continue")).not.toHaveAttribute(
      "aria-disabled",
      "true",
    );
  });
  expect(within(panel).queryByRole("alert")).toBeNull();
  expect(within(panel).queryByLabelText("Name")).toBeNull();
  expect(fetched.to("POST /api/account/passkeys")).toHaveLength(0);
});

test("a wrong password shows the hub's sentence and runs no ceremony", async () => {
  const { create } = stubPasskeys();
  const { panel } = await openPanel([], {
    "POST /api/account/passkeys/options": {
      status: 403,
      body: { detail: "The password is not right." },
    },
  });
  click(panel, "Add a passkey");
  type(panel, "Password", "a long synthetic passphrase");
  click(panel, "Continue");
  expect(await within(panel).findByRole("alert")).toHaveTextContent(
    "The password is not right.",
  );
  expect(create).not.toHaveBeenCalled();
  expect(within(panel).getByLabelText("Password")).toHaveValue("");
});

test("a name the hub refuses is shown and can be corrected without a new ceremony", async () => {
  const { create } = stubPasskeys({ create: MADE });
  const { fetched, panel } = await openPanel([], {
    "POST /api/account/passkeys/options": { body: OPTIONS },
    "POST /api/account/passkeys": [
      {
        status: 422,
        body: { detail: "A passkey's name is 1 to 60 characters." },
      },
      {
        body: {
          id: 4,
          name: "Mac",
          created_ms: 1,
          last_used_ms: null,
          here: true,
        },
      },
    ],
  });
  click(panel, "Add a passkey");
  type(panel, "Password", "a long synthetic passphrase");
  click(panel, "Continue");
  const name = await within(panel).findByLabelText("Name");
  fireEvent.input(name, { target: { value: "" } });
  click(panel, "Save passkey");
  expect(await within(panel).findByRole("alert")).toHaveTextContent(
    "A passkey's name is 1 to 60 characters.",
  );
  fireEvent.input(within(panel).getByLabelText("Name"), {
    target: { value: "Mac" },
  });
  click(panel, "Save passkey");
  await within(panel).findByText("Mac");
  expect(create).toHaveBeenCalledOnce();
  expect(fetched.to("POST /api/account/passkeys")).toHaveLength(2);
});

test("a refusal at Save other than the name's starts again from the password, with its sentence", async () => {
  const { create } = stubPasskeys({ create: MADE });
  const { fetched, panel } = await openPanel([], {
    "POST /api/account/passkeys/options": { body: OPTIONS },
    "POST /api/account/passkeys": {
      status: 409,
      body: { detail: "That took too long. Try again." },
    },
  });
  click(panel, "Add a passkey");
  type(panel, "Password", "a long synthetic passphrase");
  click(panel, "Continue");
  await within(panel).findByLabelText("Name");
  click(panel, "Save passkey");
  expect(await within(panel).findByRole("alert")).toHaveTextContent(
    "That took too long. Try again.",
  );
  // The ceremony's challenge is spent, so the name step would only be refused again.
  expect(within(panel).queryByLabelText("Name")).toBeNull();
  expect(within(panel).getByLabelText("Password")).toHaveValue("");
  type(panel, "Password", "a long synthetic passphrase");
  click(panel, "Continue");
  await within(panel).findByLabelText("Name");
  expect(create).toHaveBeenCalledTimes(2);
  expect(fetched.to("POST /api/account/passkeys/options")).toHaveLength(2);
});

test("Cancel leaves Add without sending anything", async () => {
  stubPasskeys();
  const { fetched, panel } = await openPanel([]);
  click(panel, "Add a passkey");
  click(panel, "Cancel");
  expect(within(panel).queryByLabelText("Password")).toBeNull();
  expect(button(panel, "Add a passkey")).toBeInTheDocument();
  expect(fetched.to("POST /api/account/passkeys/options")).toHaveLength(0);
});

test("Rename asks for nothing more and shows the new name", async () => {
  const { fetched, panel } = await openPanel([PHONE], {
    "PATCH /api/account/passkeys/1": { body: { ...PHONE, name: "Old phone" } },
  });
  click(panel, "Rename Phone");
  const name = within(panel).getByLabelText("Name");
  expect(name).toHaveValue("Phone");
  fireEvent.input(name, { target: { value: "Old phone" } });
  click(panel, "Save name");
  await within(panel).findByText("Old phone");
  expect(fetched.to("PATCH /api/account/passkeys/1")[0]?.body).toEqual({
    name: "Old phone",
  });
  expect(within(panel).queryByLabelText("Name")).toBeNull();
});

test("a refused rename shows the hub's sentence and keeps the form", async () => {
  const { panel } = await openPanel([PHONE], {
    "PATCH /api/account/passkeys/1": {
      status: 422,
      body: { detail: "A passkey's name is 1 to 60 characters." },
    },
  });
  click(panel, "Rename Phone");
  click(panel, "Save name");
  expect(await within(panel).findByRole("alert")).toHaveTextContent(
    "A passkey's name is 1 to 60 characters.",
  );
  expect(within(panel).getByLabelText("Name")).toBeInTheDocument();
});

test("Remove asks for the password and a code, and sends both", async () => {
  const { fetched, panel } = await openPanel([PHONE, LAPTOP], {
    "POST /api/account/passkeys/2/remove": { body: { left: 1 } },
  });
  click(panel, "Remove Laptop");
  type(panel, "Password", "a long synthetic passphrase");
  type(panel, "Code from your authenticator or a recovery code", "123456");
  click(panel, "Remove passkey");
  await vi.waitFor(() => {
    expect(within(panel).queryByText("Laptop")).toBeNull();
  });
  expect(fetched.to("POST /api/account/passkeys/2/remove")[0]?.body).toEqual({
    password: "a long synthetic passphrase",
    code: "123456",
  });
  expect(within(panel).getAllByRole("listitem")).toHaveLength(1);
  expect(panel).not.toHaveTextContent("That was your last passkey");
});

test("the password and code are in uncontrolled password fields that are emptied as the request goes", async () => {
  const { panel } = await openPanel([PHONE, LAPTOP], {
    "POST /api/account/passkeys/2/remove": {
      status: 403,
      body: { detail: "The password, code or passkey is not right." },
    },
  });
  click(panel, "Remove Laptop");
  const password = within(panel).getByLabelText("Password");
  const code = within(panel).getByLabelText(
    "Code from your authenticator or a recovery code",
  );
  expect(password).toHaveAttribute("type", "password");
  expect(code).toHaveAttribute("type", "password");
  fireEvent.input(password, {
    target: { value: "a long synthetic passphrase" },
  });
  fireEvent.input(code, { target: { value: "123456" } });
  click(panel, "Remove passkey");
  expect(await within(panel).findByRole("alert")).toHaveTextContent(
    "The password, code or passkey is not right.",
  );
  expect(password).toHaveValue("");
  expect(code).toHaveValue("");
});

test("removing the last passkey says the password and code work as before", async () => {
  const { panel } = await openPanel([PHONE], {
    "POST /api/account/passkeys/1/remove": { body: { left: 0 } },
  });
  click(panel, "Remove Phone");
  type(panel, "Password", "a long synthetic passphrase");
  type(panel, "Code from your authenticator or a recovery code", "123456");
  click(panel, "Remove passkey");
  await vi.waitFor(() => {
    expect(within(panel).getByRole("status")).toHaveTextContent(
      "That was your last passkey. You sign in with your password and code, as before.",
    );
  });
  expect(within(panel).queryByRole("listitem")).toBeNull();
});

test("Use a passkey instead is offered only with another passkey made here", async () => {
  stubPasskeys();
  const alone = await openPanel([PHONE]);
  click(alone.panel, "Remove Phone");
  expect(
    within(alone.panel).queryByRole("button", {
      name: "Use a passkey instead",
    }),
  ).toBeNull();
});

test("a passkey made at another address does not count as another one", async () => {
  stubPasskeys();
  const { panel } = await openPanel([PHONE, ELSEWHERE]);
  click(panel, "Remove Phone");
  expect(
    within(panel).queryByRole("button", { name: "Use a passkey instead" }),
  ).toBeNull();
});

test("nor in a browser that cannot use passkeys", async () => {
  const { panel } = await openPanel([PHONE, LAPTOP]);
  click(panel, "Remove Phone");
  expect(
    within(panel).queryByRole("button", { name: "Use a passkey instead" }),
  ).toBeNull();
});

test("removing with another passkey gets options for confirming first, then sends the password and the passkey", async () => {
  const { get } = stubPasskeys({ get: ASSERTED });
  const { fetched, panel } = await openPanel([PHONE, LAPTOP], {
    "POST /api/auth/passkey/options": { body: OPTIONS },
    "POST /api/account/passkeys/1/remove": { body: { left: 1 } },
  });
  click(panel, "Remove Phone");
  click(panel, "Use a passkey instead");
  expect(
    within(panel).queryByLabelText(
      "Code from your authenticator or a recovery code",
    ),
  ).toBeNull();
  type(panel, "Password", "a long synthetic passphrase");
  click(panel, "Remove passkey");
  await vi.waitFor(() => {
    expect(within(panel).queryByText("Phone")).toBeNull();
  });
  // The one being removed cannot vouch for itself, so the browser is not to offer it.
  expect(fetched.to("POST /api/auth/passkey/options")[0]?.body).toEqual({
    purpose: "confirm",
    except: 1,
  });
  expect(get).toHaveBeenCalledOnce();
  const [call] = fetched.to("POST /api/account/passkeys/1/remove");
  expect(call?.body).toEqual({
    password: "a long synthetic passphrase",
    passkey: {
      challenge_id: "challenge-9",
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
    },
  });
  expect(order(fetched.calls, "/api/auth/passkey/options")).toBeLessThan(
    order(fetched.calls, "/api/account/passkeys/1/remove"),
  );
});

function order(calls: { path: string }[], path: string): number {
  return calls.findIndex((call) => call.path === path);
}

test("a cancelled ceremony on removal sends nothing and keeps the password typed", async () => {
  const { get } = stubPasskeys();
  const { fetched, panel } = await openPanel([PHONE, LAPTOP], {
    "POST /api/auth/passkey/options": { body: OPTIONS },
  });
  click(panel, "Remove Phone");
  click(panel, "Use a passkey instead");
  type(panel, "Password", "a long synthetic passphrase");
  click(panel, "Remove passkey");
  await vi.waitFor(() => {
    expect(get).toHaveBeenCalledOnce();
  });
  await vi.waitFor(() => {
    expect(button(panel, "Remove passkey")).not.toHaveAttribute(
      "aria-disabled",
      "true",
    );
  });
  expect(fetched.to("POST /api/account/passkeys/1/remove")).toHaveLength(0);
  expect(within(panel).queryByRole("alert")).toBeNull();
  expect(within(panel).getByLabelText("Password")).toHaveValue(
    "a long synthetic passphrase",
  );
});

test("Use a code instead goes back to the code field", async () => {
  stubPasskeys();
  const { panel } = await openPanel([PHONE, LAPTOP]);
  click(panel, "Remove Phone");
  click(panel, "Use a passkey instead");
  click(panel, "Use a code instead");
  expect(
    within(panel).getByLabelText(
      "Code from your authenticator or a recovery code",
    ),
  ).toBeInTheDocument();
});

test("Cancel closes the question without sending anything", async () => {
  const { fetched, panel } = await openPanel([PHONE, LAPTOP]);
  click(panel, "Remove Phone");
  click(panel, "Cancel");
  expect(within(panel).queryByLabelText("Password")).toBeNull();
  expect(fetched.to("POST /api/account/passkeys/1/remove")).toHaveLength(0);
});

test("a passkey's name from the hub is shown as text", async () => {
  const { panel } = await openPanel([
    { ...PHONE, name: "<img src=x onerror=alert(1)>" },
  ]);
  expect(panel.querySelector("img")).toBeNull();
  expect(panel).toHaveTextContent("<img src=x onerror=alert(1)>");
});

test("the account page keeps its other panels beside Passkeys", async () => {
  const { panel } = await openPanel([]);
  expect(panel.closest("main")).not.toBeNull();
  for (const title of ["Change password", "New recovery codes", "Sign out"]) {
    expect(screen.getByRole("region", { name: title })).toBeInTheDocument();
  }
  fill("Current password", "x");
});

test("Cancel returns focus to the button that opened the form", async () => {
  stubPasskeys();
  const { panel } = await openPanel([PHONE, LAPTOP]);

  click(panel, "Remove Phone");
  click(panel, "Cancel");
  expect(button(panel, "Remove Phone")).toHaveFocus();

  click(panel, "Rename Laptop");
  click(panel, "Cancel");
  expect(button(panel, "Rename Laptop")).toHaveFocus();

  click(panel, "Add a passkey");
  click(panel, "Cancel");
  expect(button(panel, "Add a passkey")).toHaveFocus();
});

test("the buttons stay while a form is open, the opener marked and the others held", async () => {
  const { panel } = await openPanel([PHONE, LAPTOP]);
  click(panel, "Remove Phone");
  expect(button(panel, "Remove Phone")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  expect(button(panel, "Rename Phone")).toHaveAttribute(
    "aria-disabled",
    "true",
  );
  // Another row is not held by this one's form.
  expect(button(panel, "Rename Laptop")).not.toHaveAttribute(
    "aria-disabled",
    "true",
  );
});

test("a saved rename leaves focus on its Rename button", async () => {
  const { panel } = await openPanel([PHONE], {
    "PATCH /api/account/passkeys/1": { body: { ...PHONE, name: "Old phone" } },
  });
  click(panel, "Rename Phone");
  click(panel, "Save name");
  await within(panel).findByText("Old phone");
  expect(button(panel, "Rename Old phone")).toHaveFocus();
});

test("after a removal focus goes to Add a passkey, which is still there", async () => {
  stubPasskeys();
  const { panel } = await openPanel([PHONE, LAPTOP], {
    "POST /api/account/passkeys/2/remove": { body: { left: 1 } },
  });
  click(panel, "Remove Laptop");
  type(panel, "Password", "a long synthetic passphrase");
  type(panel, "Code from your authenticator or a recovery code", "123456");
  click(panel, "Remove passkey");
  await vi.waitFor(() => {
    expect(within(panel).queryByText("Laptop")).toBeNull();
  });
  expect(button(panel, "Add a passkey")).toHaveFocus();
});

test("with no Add button, a removal leaves focus on the list's place", async () => {
  const { panel } = await openPanel(
    [PHONE, ELSEWHERE],
    { "POST /api/account/passkeys/1/remove": { body: { left: 1 } } },
    false,
  );
  click(panel, "Remove Phone");
  type(panel, "Password", "a long synthetic passphrase");
  type(panel, "Code from your authenticator or a recovery code", "123456");
  click(panel, "Remove passkey");
  await vi.waitFor(() => {
    expect(within(panel).queryByText("Phone")).toBeNull();
  });
  expect(panel.contains(document.activeElement)).toBe(true);
  expect(document.activeElement).toHaveAttribute("tabindex", "-1");
});

test("the status is a live region that takes no room until it speaks", async () => {
  const { panel } = await openPanel([PHONE]);
  const status = within(panel).getByRole("status");
  expect(status).toBeEmptyDOMElement();
  expect(status).toHaveClass("set-said");
});

test("with no passkeys the panel says so in a sentence", async () => {
  const { panel } = await openPanel([]);
  expect(panel.querySelector("ul")).toBeNull();
  expect(panel).toHaveTextContent("No passkeys yet.");
});

function viaProxy() {
  return {
    "GET /api/auth/state": authState({
      signed_in: true,
      csrf: "token-session",
      via: "proxy",
      passkey: true,
    }),
  };
}

const FACTOR = "Code from your authenticator or a recovery code";

test("on a proxy session Add asks for a code in place of the password", async () => {
  stubUserAgent("Mozilla/5.0 (X11; Linux x86_64)", 0);
  stubPasskeys({ create: MADE });
  const { fetched, panel } = await openPanel([PHONE], {
    ...viaProxy(),
    "POST /api/account/passkeys/options": { body: OPTIONS },
  });
  click(panel, "Add a passkey");
  expect(within(panel).queryByLabelText("Password")).toBeNull();
  const code = within(panel).getByLabelText(FACTOR);
  expect(code).toHaveAttribute("type", "password");
  fireEvent.input(code, { target: { value: "123456" } });
  click(panel, "Continue");
  await within(panel).findByLabelText("Name");
  expect(fetched.to("POST /api/account/passkeys/options")[0]?.body).toEqual({
    code: "123456",
  });
  expect(code).not.toBeInTheDocument();
});

test("on a proxy session Add can confirm with a passkey first, then makes the new one", async () => {
  const { create, get } = stubPasskeys({ create: MADE, get: ASSERTED });
  const { fetched, panel } = await openPanel([PHONE], {
    ...viaProxy(),
    "POST /api/auth/passkey/options": { body: OPTIONS },
    "POST /api/account/passkeys/options": {
      body: { ...OPTIONS, challenge_id: "challenge-new" },
    },
  });
  click(panel, "Add a passkey");
  click(panel, "Use a passkey instead");
  expect(within(panel).queryByLabelText(FACTOR)).toBeNull();
  click(panel, "Continue");
  await within(panel).findByLabelText("Name");
  expect(get).toHaveBeenCalledOnce();
  expect(create).toHaveBeenCalledOnce();
  expect(fetched.to("POST /api/auth/passkey/options")[0]?.body).toEqual({
    purpose: "confirm",
  });
  const body = fetched.to("POST /api/account/passkeys/options")[0]?.body as {
    password?: string;
    passkey: { challenge_id: string };
  };
  expect(body.password).toBeUndefined();
  expect(body.passkey.challenge_id).toBe("challenge-9");
});

test("on a proxy session a wrong code on Add shows the hub's sentence", async () => {
  const { create } = stubPasskeys();
  const { panel } = await openPanel([], {
    ...viaProxy(),
    "POST /api/account/passkeys/options": {
      status: 403,
      body: { detail: "The code or passkey is not right." },
    },
  });
  click(panel, "Add a passkey");
  type(panel, FACTOR, "000000");
  click(panel, "Continue");
  expect(await within(panel).findByRole("alert")).toHaveTextContent(
    "The code or passkey is not right.",
  );
  expect(create).not.toHaveBeenCalled();
  expect(within(panel).getByLabelText(FACTOR)).toHaveValue("");
});

test("on a proxy session Remove asks for a code alone", async () => {
  const { fetched, panel } = await openPanel([PHONE, LAPTOP], {
    ...viaProxy(),
    "POST /api/account/passkeys/2/remove": { body: { left: 1 } },
  });
  click(panel, "Remove Laptop");
  expect(within(panel).queryByLabelText("Password")).toBeNull();
  type(panel, FACTOR, "123456");
  click(panel, "Remove passkey");
  await vi.waitFor(() => {
    expect(within(panel).queryByText("Laptop")).toBeNull();
  });
  expect(fetched.to("POST /api/account/passkeys/2/remove")[0]?.body).toEqual({
    code: "123456",
  });
});

test("on a proxy session Remove can use another passkey alone", async () => {
  stubPasskeys({ get: ASSERTED });
  const { fetched, panel } = await openPanel([PHONE, LAPTOP], {
    ...viaProxy(),
    "POST /api/auth/passkey/options": { body: OPTIONS },
    "POST /api/account/passkeys/1/remove": { body: { left: 1 } },
  });
  click(panel, "Remove Phone");
  click(panel, "Use a passkey instead");
  click(panel, "Remove passkey");
  await vi.waitFor(() => {
    expect(within(panel).queryByText("Phone")).toBeNull();
  });
  expect(fetched.to("POST /api/auth/passkey/options")[0]?.body).toEqual({
    purpose: "confirm",
    except: 1,
  });
  const body = fetched.to("POST /api/account/passkeys/1/remove")[0]
    ?.body as Record<string, unknown>;
  expect(Object.keys(body)).toEqual(["passkey"]);
});

test("draws the passkeys this session last read while it reads again", async () => {
  keep("/api/account/passkeys", { passkeys: [PHONE], possible: true });
  await openPanel([], { "GET /api/account/passkeys": { hang: true } });
});
