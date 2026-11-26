import { expect, test, vi } from "vitest";

import { stubPasskeys } from "../test-helpers";
import {
  create,
  fromBase64Url,
  get,
  PasskeyError,
  passkeysWork,
  toBase64Url,
} from "./webauthn";

function bytes(buffer: ArrayBuffer): number[] {
  return [...new Uint8Array(buffer)];
}

function buffer(...values: number[]): ArrayBuffer {
  return new Uint8Array(values).buffer;
}

test("base64url has no padding and uses - and _ in place of + and /", () => {
  // 0xfb 0xff 0xbe is "+/++" in plain base64.
  expect(toBase64Url(buffer(0xfb, 0xff, 0xbe))).toBe("-_--");
  expect(toBase64Url(buffer(0xfb))).toBe("-w");
  expect(toBase64Url(buffer(0xfb, 0xff))).toBe("-_8");
  expect(toBase64Url(buffer())).toBe("");
});

test("base64url reads back what it wrote, with or without padding", () => {
  for (const sample of [[], [0], [0xfb], [0xfb, 0xff], [0xfb, 0xff, 0xbe]]) {
    expect(bytes(fromBase64Url(toBase64Url(buffer(...sample))))).toEqual(
      sample,
    );
  }
  expect(bytes(fromBase64Url("-w=="))).toEqual([0xfb]);
});

test("passkeys work only where the browser has WebAuthn and the context is secure", () => {
  expect(passkeysWork()).toBe(false);
  stubPasskeys();
  expect(passkeysWork()).toBe(true);
  vi.stubGlobal("isSecureContext", false);
  expect(passkeysWork()).toBe(false);
});

const REGISTRATION = {
  challenge: "-_--",
  rp: { id: "panoptes.example", name: "Panoptes" },
  user: { id: "-w", name: "owner", displayName: "owner" },
  pubKeyCredParams: [{ type: "public-key", alg: -7 }],
  excludeCredentials: [{ id: "-_8", type: "public-key" }],
  authenticatorSelection: {
    residentKey: "required",
    userVerification: "required",
  },
  attestation: "none",
};

test("create turns the options' base64url fields into buffers and the answer into JSON", async () => {
  const response = {
    clientDataJSON: buffer(1, 2),
    attestationObject: buffer(0xfb, 0xff),
    getTransports: () => ["internal", "hybrid"],
  };
  const { create: made } = stubPasskeys({
    create: {
      id: "-_8",
      rawId: buffer(0xfb, 0xff),
      type: "public-key",
      authenticatorAttachment: "platform",
      response,
      getClientExtensionResults: () => ({ credProps: { rk: true } }),
    },
  });

  const credential = await create(REGISTRATION);

  const [[given]] = made.mock.calls as unknown as [
    [{ publicKey: Record<string, unknown> }],
  ];
  const key = given.publicKey as {
    challenge: ArrayBuffer;
    user: { id: ArrayBuffer; name: string };
    excludeCredentials: { id: ArrayBuffer; type: string }[];
    rp: { id: string };
  };
  expect(bytes(key.challenge)).toEqual([0xfb, 0xff, 0xbe]);
  expect(bytes(key.user.id)).toEqual([0xfb]);
  expect(key.user.name).toBe("owner");
  expect(bytes(key.excludeCredentials[0]?.id ?? buffer())).toEqual([
    0xfb, 0xff,
  ]);
  expect(key.excludeCredentials[0]?.type).toBe("public-key");
  expect(key.rp.id).toBe("panoptes.example");
  // The hub's copy is not touched.
  expect(REGISTRATION.challenge).toBe("-_--");

  expect(credential).toEqual({
    id: "-_8",
    rawId: "-_8",
    type: "public-key",
    authenticatorAttachment: "platform",
    clientExtensionResults: { credProps: { rk: true } },
    response: {
      clientDataJSON: "AQI",
      attestationObject: "-_8",
      transports: ["internal", "hybrid"],
    },
  });
});

test("create leaves transports out when the browser cannot say", async () => {
  stubPasskeys({
    create: {
      id: "a",
      rawId: buffer(1),
      type: "public-key",
      response: { clientDataJSON: buffer(1), attestationObject: buffer(2) },
      getClientExtensionResults: () => ({}),
    },
  });
  const credential = (await create(REGISTRATION)) as {
    response: Record<string, unknown>;
    authenticatorAttachment: unknown;
  };
  expect(credential.response).not.toHaveProperty("transports");
  expect(credential.authenticatorAttachment).toBeNull();
});

const ASSERTION = {
  challenge: "-_--",
  rpId: "panoptes.example",
  timeout: 60000,
  userVerification: "required",
  allowCredentials: [{ id: "-_8", type: "public-key" }],
};

test("get answers with the assertion's fields as base64url", async () => {
  const { get: asked } = stubPasskeys({
    get: {
      id: "-_8",
      rawId: buffer(0xfb, 0xff),
      type: "public-key",
      authenticatorAttachment: "cross-platform",
      response: {
        clientDataJSON: buffer(1, 2),
        authenticatorData: buffer(3),
        signature: buffer(0xfb, 0xff, 0xbe),
        userHandle: buffer(0xfb),
      },
      getClientExtensionResults: () => ({}),
    },
  });

  const credential = await get(ASSERTION);

  const [[given]] = asked.mock.calls as unknown as [
    [
      {
        publicKey: {
          challenge: ArrayBuffer;
          allowCredentials: { id: ArrayBuffer }[];
        };
      },
    ],
  ];
  expect(bytes(given.publicKey.challenge)).toEqual([0xfb, 0xff, 0xbe]);
  expect(bytes(given.publicKey.allowCredentials[0]?.id ?? buffer())).toEqual([
    0xfb, 0xff,
  ]);
  expect(credential).toEqual({
    id: "-_8",
    rawId: "-_8",
    type: "public-key",
    authenticatorAttachment: "cross-platform",
    clientExtensionResults: {},
    response: {
      clientDataJSON: "AQI",
      authenticatorData: "Aw",
      signature: "-_--",
      userHandle: "-w",
    },
  });
});

test("get has no allowed credentials to convert when the options name none", async () => {
  const { get: asked } = stubPasskeys({
    get: {
      id: "a",
      rawId: buffer(1),
      type: "public-key",
      response: {
        clientDataJSON: buffer(1),
        authenticatorData: buffer(2),
        signature: buffer(3),
        userHandle: null,
      },
      getClientExtensionResults: () => ({}),
    },
  });
  const open: Record<string, unknown> = { ...ASSERTION };
  delete open.allowCredentials;
  const credential = (await get(open)) as {
    response: { userHandle: unknown };
  };
  const [[given]] = asked.mock.calls as unknown as [
    [{ publicKey: Record<string, unknown> }],
  ];
  expect(given.publicKey).not.toHaveProperty("allowCredentials");
  expect(credential.response.userHandle).toBeNull();
});

test("a cancelled ceremony is null, not an error", async () => {
  const { get: asked, create: made } = stubPasskeys();
  const cancelled = new DOMException("Cancelled.", "NotAllowedError");
  asked.mockRejectedValueOnce(cancelled);
  made.mockRejectedValueOnce(cancelled);
  expect(await get(ASSERTION)).toBeNull();
  expect(await create(REGISTRATION)).toBeNull();
});

test("a browser with nothing to answer is null too", async () => {
  stubPasskeys();
  expect(await get(ASSERTION)).toBeNull();
});

test("an authenticator that already holds a passkey is told in a sentence", async () => {
  const { create: made } = stubPasskeys();
  made.mockRejectedValueOnce(new DOMException("Held.", "InvalidStateError"));
  const failure = await create(REGISTRATION).catch((caught: unknown) => caught);
  expect(failure).toBeInstanceOf(PasskeyError);
  expect((failure as PasskeyError).message).toBe(
    "This device already has a passkey for Panoptes.",
  );
});

test("any other failure is a sentence that quotes nothing from the browser", async () => {
  const { get: asked } = stubPasskeys();
  asked.mockRejectedValueOnce(new Error("secret detail from the browser"));
  const failure = await get(ASSERTION).catch((caught: unknown) => caught);
  expect(failure).toBeInstanceOf(PasskeyError);
  expect((failure as PasskeyError).message).toBe(
    "The browser could not use a passkey.",
  );
});
