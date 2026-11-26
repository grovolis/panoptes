// The browser's side of a passkey ceremony. The hub's options and the answer
// it reads are JSON with base64url strings; the browser's API wants buffers.
// The conversion is done here, both ways, so that nothing depends on how far a
// browser has got with `toJSON` and `parse*FromJSON`.

export class PasskeyError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "PasskeyError";
  }
}

const HELD = "This device already has a passkey for Panoptes.";
const FAILED = "The browser could not use a passkey.";

export function passkeysWork(): boolean {
  return (
    typeof window !== "undefined" &&
    "PublicKeyCredential" in window &&
    window.isSecureContext
  );
}

export function toBase64Url(buffer: ArrayBuffer): string {
  let binary = "";
  for (const byte of new Uint8Array(buffer)) {
    binary += String.fromCharCode(byte);
  }
  return btoa(binary)
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replaceAll("=", "");
}

export function fromBase64Url(text: string): ArrayBuffer {
  const plain = text.replaceAll("-", "+").replaceAll("_", "/");
  const binary = atob(plain.padEnd(Math.ceil(plain.length / 4) * 4, "="));
  const bytes = new Uint8Array(binary.length);
  for (let at = 0; at < binary.length; at += 1) {
    bytes[at] = binary.charCodeAt(at);
  }
  return bytes.buffer;
}

type Described = { id: string } & Record<string, unknown>;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function described(list: unknown): unknown {
  if (!Array.isArray(list)) return list;
  return list.map((entry: unknown) =>
    isRecord(entry) && typeof entry.id === "string"
      ? { ...(entry as Described), id: fromBase64Url(entry.id) }
      : entry,
  );
}

// A copy, so that the options the caller holds are left as they came.
function decoded(options: unknown): Record<string, unknown> {
  if (!isRecord(options) || typeof options.challenge !== "string") {
    throw new PasskeyError(FAILED);
  }
  const key: Record<string, unknown> = {
    ...options,
    challenge: fromBase64Url(options.challenge),
  };
  const user = options.user;
  if (isRecord(user) && typeof user.id === "string") {
    key.user = { ...user, id: fromBase64Url(user.id) };
  }
  for (const name of ["excludeCredentials", "allowCredentials"]) {
    if (name in options) key[name] = described(options[name]);
  }
  return key;
}

type Answered = {
  id: string;
  rawId: ArrayBuffer;
  type: string;
  authenticatorAttachment?: string | null;
  response: Record<string, unknown>;
  getClientExtensionResults?: () => unknown;
};

function answerFields(response: Record<string, unknown>, names: string[]) {
  const fields: Record<string, unknown> = {};
  for (const name of names) {
    const value = response[name];
    if (value === null) {
      fields[name] = null;
    } else if (value !== undefined) {
      fields[name] = toBase64Url(value as ArrayBuffer);
    }
  }
  return fields;
}

function credentialJson(answer: Answered, names: string[]): unknown {
  const response = answerFields(answer.response, ["clientDataJSON", ...names]);
  const transports = (
    answer.response as { getTransports?: () => string[] }
  ).getTransports?.();
  if (transports !== undefined) response.transports = transports;
  return {
    id: answer.id,
    rawId: toBase64Url(answer.rawId),
    type: answer.type,
    authenticatorAttachment: answer.authenticatorAttachment ?? null,
    clientExtensionResults: answer.getClientExtensionResults?.() ?? {},
    response,
  };
}

// A cancelled or timed-out ceremony is the owner's own choice, not a failure.
async function ceremony(
  run: () => Promise<Credential | null>,
): Promise<Answered | null> {
  try {
    return (await run()) as Answered | null;
  } catch (caught) {
    if (caught instanceof DOMException) {
      if (caught.name === "NotAllowedError") return null;
      if (caught.name === "InvalidStateError") throw new PasskeyError(HELD);
    }
    // What the browser says can name the device, so none of it is passed on.
    throw new PasskeyError(FAILED);
  }
}

export async function create(options: unknown): Promise<unknown> {
  const publicKey = decoded(
    options,
  ) as unknown as PublicKeyCredentialCreationOptions;
  const made = await ceremony(() =>
    navigator.credentials.create({ publicKey }),
  );
  return made === null ? null : credentialJson(made, ["attestationObject"]);
}

export async function get(options: unknown): Promise<unknown> {
  const publicKey = decoded(
    options,
  ) as unknown as PublicKeyCredentialRequestOptions;
  const got = await ceremony(() => navigator.credentials.get({ publicKey }));
  return got === null
    ? null
    : credentialJson(got, ["authenticatorData", "signature", "userHandle"]);
}
