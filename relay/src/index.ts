const MAX_BODY = 3 * 1024;
const MAX_BLOB = 2 * 1024;
// version byte, ephemeral public key, nonce, GCM tag: a sealed payload is never shorter
const MIN_BLOB = 1 + 65 + 12 + 16;
const BLOB_VERSION = 0x01;
const MAX_APNS_ANSWER = 4 * 1024;
// below the hub's own 10 s, so that it hears 502 rather than giving up on us
const APNS_TIMEOUT_MS = 8_000;
// Apple refuses a provider token older than an hour and throttles one renewed too often.
const JWT_LIFETIME_S = 50 * 60;

const KEYS = ["blob", "collapse", "environment", "token"];
const TOKEN = /^[0-9a-f]{64,200}$/;
const BASE64URL = /^[A-Za-z0-9_-]+$/;
const COLLAPSE = /^[A-Za-z0-9:_-]{1,64}$/;
const REASON = /^[A-Za-z]{1,64}$/;
const GONE_REASONS = new Set([
  "BadDeviceToken",
  "Unregistered",
  "DeviceTokenNotForTopic",
]);
const TOKEN_REASONS = new Set(["ExpiredProviderToken", "InvalidProviderToken"]);

const HOSTS = {
  sandbox: "https://api.sandbox.push.apple.com",
  production: "https://api.push.apple.com",
} as const;

type Environment = keyof typeof HOSTS;

interface Push {
  token: string;
  environment: Environment;
  blob: string;
  collapse: string | null;
}

export default {
  async fetch(request, env): Promise<Response> {
    const url = new URL(request.url);
    if (url.pathname !== "/v1/push") {
      return answer(404, { error: "Not found." });
    }
    if (request.method !== "POST") {
      return answer(405, { error: "Only POST is allowed." }, { allow: "POST" });
    }
    // Counted before the body is read, so that a flood of junk is limited too.
    const caller = request.headers.get("cf-connecting-ip") ?? "unknown";
    if (!(await allowed(env.CALLER_LIMIT, `caller:${caller}`))) {
      return tooMany("caller");
    }

    let push: Push;
    try {
      push = await readPush(request);
    } catch {
      // A malformed body and one that broke off while being read are refused alike.
      log({ outcome: "refused" });
      return answer(400, {
        error: "The body is not a push this relay will send.",
      });
    }

    if (!(await allowed(env.TOKEN_LIMIT, `token:${push.token}`))) {
      return tooMany("token");
    }
    return send(push, env);
  },
} satisfies ExportedHandler<Env>;

async function readPush(request: Request): Promise<Push> {
  const type = request.headers.get("content-type") ?? "";
  if (!/^application\/json\s*(;|$)/i.test(type)) {
    throw new Error("refused");
  }
  const declared = request.headers.get("content-length");
  if (declared !== null && !(Number(declared) <= MAX_BODY)) {
    throw new Error("refused");
  }
  const bytes = await readCapped(request.body, MAX_BODY);
  if (bytes === null) {
    throw new Error("refused");
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(
      new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(bytes),
    );
  } catch {
    throw new Error("refused");
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    throw new Error("refused");
  }
  const body = parsed as Record<string, unknown>;
  const keys = Object.keys(body).sort();
  if (keys.length !== KEYS.length || keys.some((key, i) => key !== KEYS[i])) {
    throw new Error("refused");
  }

  const { token, environment, blob, collapse } = body;
  if (typeof token !== "string" || !TOKEN.test(token)) {
    throw new Error("refused");
  }
  if (environment !== "sandbox" && environment !== "production") {
    throw new Error("refused");
  }
  if (typeof blob !== "string" || !validBlob(blob)) {
    throw new Error("refused");
  }
  if (
    collapse !== null &&
    (typeof collapse !== "string" || !COLLAPSE.test(collapse))
  ) {
    throw new Error("refused");
  }
  return { token, environment, blob, collapse };
}

function validBlob(blob: string): boolean {
  // An encoding longer than this cannot decode to MAX_BLOB bytes or fewer.
  if (
    blob.length > Math.ceil((MAX_BLOB * 4) / 3) ||
    !BASE64URL.test(blob) ||
    blob.length % 4 === 1
  ) {
    return false;
  }
  const bytes = decodeBase64url(blob);
  return (
    bytes.length >= MIN_BLOB &&
    bytes.length <= MAX_BLOB &&
    bytes[0] === BLOB_VERSION
  );
}

function decodeBase64url(text: string): Uint8Array {
  const binary = atob(text.replaceAll("-", "+").replaceAll("_", "/"));
  return Uint8Array.from(binary, (c) => c.charCodeAt(0));
}

function encodeBase64url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) {
    binary += String.fromCharCode(byte);
  }
  return btoa(binary)
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replace(/=+$/, "");
}

/** Reads at most `cap` bytes, or answers null for a longer body. */
async function readCapped(
  stream: ReadableStream<Uint8Array> | null,
  cap: number,
): Promise<Uint8Array | null> {
  if (stream === null) {
    return new Uint8Array();
  }
  const reader = stream.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) {
      break;
    }
    size += value.byteLength;
    if (size > cap) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return bytes;
}

async function allowed(limiter: RateLimit, key: string): Promise<boolean> {
  // Hashed so that not even the limiter's counters hold a device token or an address.
  const digest = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(key),
  );
  const { success } = await limiter.limit({
    key: encodeBase64url(new Uint8Array(digest)),
  });
  return success;
}

function tooMany(limit: "caller" | "token"): Response {
  log({ outcome: "limited", limit });
  return answer(
    429,
    { error: "Too many pushes; try again later." },
    { "retry-after": "60" },
  );
}

async function send(push: Push, env: Env): Promise<Response> {
  let jwt: string;
  try {
    jwt = await providerToken(env);
  } catch {
    log({ outcome: "failed", cause: "key" });
    return answer(502, { error: "The relay could not reach Apple." });
  }

  const headers: Record<string, string> = {
    authorization: `bearer ${jwt}`,
    "apns-topic": env.APNS_TOPIC,
    "apns-push-type": "alert",
    "apns-priority": "10",
    "content-type": "application/json",
  };
  if (push.collapse !== null) {
    headers["apns-collapse-id"] = push.collapse;
  }
  const payload = {
    aps: {
      alert: { title: "Panoptes", body: "Something needs you." },
      "mutable-content": 1,
      sound: "default",
    },
    p: push.blob,
  };

  let response: Response;
  try {
    response = await fetch(
      `${HOSTS[push.environment]}/3/device/${push.token}`,
      {
        method: "POST",
        headers,
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(APNS_TIMEOUT_MS),
      },
    );
  } catch {
    log({ outcome: "failed", cause: "network" });
    return answer(502, { error: "The relay could not reach Apple." });
  }

  const status = response.status;
  if (status === 200) {
    await response.body?.cancel();
    log({ outcome: "sent", status });
    return answer(200, { sent: true });
  }
  const reason = await apnsReason(response);
  if (TOKEN_REASONS.has(reason)) {
    forgetProviderToken();
  }
  if (status === 410 || (status === 400 && GONE_REASONS.has(reason))) {
    log({ outcome: "gone", status, reason });
    return answer(410, { gone: true });
  }
  if (status === 429) {
    log({ outcome: "limited", limit: "apns", status, reason });
    return answer(
      429,
      { error: "Too many pushes; try again later." },
      { "retry-after": "60" },
    );
  }
  log({ outcome: "failed", status, reason });
  return answer(502, { error: "Apple did not take the push." });
}

/** APNs' reason word, or "other": the only part of its answer worth keeping. */
async function apnsReason(response: Response): Promise<string> {
  try {
    const bytes = await readCapped(response.body, MAX_APNS_ANSWER);
    if (bytes === null) {
      return "other";
    }
    const body: unknown = JSON.parse(new TextDecoder().decode(bytes));
    if (typeof body === "object" && body !== null && "reason" in body) {
      const { reason } = body;
      if (typeof reason === "string" && REASON.test(reason)) {
        return reason;
      }
    }
  } catch {
    // An unreadable answer is treated like one without a reason.
  }
  return "other";
}

interface CachedToken {
  material: string;
  issuedAt: number;
  jwt: string;
}

// Kept for the isolate's life: Apple wants one provider token reused, not one per push.
let cached: CachedToken | null = null;

function forgetProviderToken(): void {
  cached = null;
}

async function providerToken(env: Env): Promise<string> {
  const now = Math.floor(Date.now() / 1000);
  const material = `${env.APNS_TEAM_ID}\n${env.APNS_KEY_ID}\n${env.APNS_KEY}`;
  if (
    cached !== null &&
    cached.material === material &&
    now - cached.issuedAt < JWT_LIFETIME_S
  ) {
    return cached.jwt;
  }
  const key = await crypto.subtle.importKey(
    "pkcs8",
    pemBody(env.APNS_KEY),
    { name: "ECDSA", namedCurve: "P-256" },
    false,
    ["sign"],
  );
  const encoder = new TextEncoder();
  const header = encodeBase64url(
    encoder.encode(JSON.stringify({ alg: "ES256", kid: env.APNS_KEY_ID })),
  );
  const claims = encodeBase64url(
    encoder.encode(JSON.stringify({ iss: env.APNS_TEAM_ID, iat: now })),
  );
  const input = `${header}.${claims}`;
  // WebCrypto signs ECDSA as r || s, which is already the form JWS wants.
  const signature = await crypto.subtle.sign(
    { name: "ECDSA", hash: "SHA-256" },
    key,
    encoder.encode(input),
  );
  const jwt = `${input}.${encodeBase64url(new Uint8Array(signature))}`;
  cached = { material, issuedAt: now, jwt };
  return jwt;
}

function pemBody(pem: string): Uint8Array<ArrayBuffer> {
  const text = pem
    .replace(/-----BEGIN PRIVATE KEY-----/, "")
    .replace(/-----END PRIVATE KEY-----/, "")
    .replace(/\s+/g, "");
  const binary = atob(text);
  return Uint8Array.from(binary, (c) => c.charCodeAt(0));
}

function answer(
  status: number,
  body: object,
  headers: Record<string, string> = {},
): Response {
  return Response.json(body, {
    status,
    headers: { "cache-control": "no-store", ...headers },
  });
}

/** Every log line goes through here, and none carries a token, a blob or an address. */
function log(fields: Record<string, string | number>): void {
  console.log(JSON.stringify({ event: "push", ...fields }));
}
