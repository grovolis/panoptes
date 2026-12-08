import { env, exports } from "cloudflare:workers";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
  type MockInstance,
} from "vitest";
import worker from "../src/index";

const DEVICE = "a1".repeat(32);
const CALLER = "192.0.2.10";
const REFUSAL = { error: "The body is not a push this relay will send." };

type WorkerRequest = Parameters<typeof worker.fetch>[0];

let keyIds = 0;
let fetchSpy: MockInstance<typeof fetch>;

/** A limiter that admits or refuses everything and remembers the keys it was asked about. */
function limiter(success = true): RateLimit & { keys: string[] } {
  const keys: string[] = [];
  return {
    keys,
    limit: ({ key }) => {
      keys.push(key);
      return Promise.resolve({ success });
    },
  };
}

/**
 * The test env with its own key id, so that each test signs afresh rather than reusing a
 * provider token another test left in the isolate's cache.
 */
function testEnv(overrides: Partial<Env> = {}): Env {
  keyIds += 1;
  return {
    APNS_TOPIC: env.APNS_TOPIC,
    APNS_KEY: env.APNS_KEY,
    APNS_KEY_ID: `KEY${String(keyIds).padStart(7, "0")}`,
    APNS_TEAM_ID: env.APNS_TEAM_ID,
    TOKEN_LIMIT: limiter(),
    CALLER_LIMIT: limiter(),
    ...overrides,
  };
}

function base64url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) {
    binary += String.fromCharCode(byte);
  }
  return btoa(binary)
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replace(/=+$/, "");
}

function fromBase64url(text: string): Uint8Array<ArrayBuffer> {
  const binary = atob(text.replaceAll("-", "+").replaceAll("_", "/"));
  return Uint8Array.from(binary, (c) => c.charCodeAt(0));
}

/** A blob of the sealed payload's shape: version 1 and `size` bytes in all. */
function blob(size = 1 + 65 + 12 + 16 + 40, first = 0x01): string {
  const bytes = new Uint8Array(size);
  crypto.getRandomValues(bytes);
  bytes[0] = first;
  return base64url(bytes);
}

function push(
  overrides: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    token: DEVICE,
    environment: "sandbox",
    blob: blob(),
    collapse: "issue-42",
    ...overrides,
  };
}

function without(key: string): Record<string, unknown> {
  return Object.fromEntries(
    Object.entries(push()).filter(([name]) => name !== key),
  );
}

function request(
  body: string,
  init: {
    method?: string;
    path?: string;
    headers?: Record<string, string>;
  } = {},
): WorkerRequest {
  const method = init.method ?? "POST";
  return new Request(`https://relay.example${init.path ?? "/v1/push"}`, {
    method,
    headers: {
      "content-type": "application/json",
      "cf-connecting-ip": CALLER,
      ...init.headers,
    },
    body: method === "GET" || method === "HEAD" ? null : body,
  });
}

async function send(
  body: Record<string, unknown> | string,
  relayEnv: Env = testEnv(),
  init: Parameters<typeof request>[1] = {},
): Promise<Response> {
  const text = typeof body === "string" ? body : JSON.stringify(body);
  return worker.fetch(request(text, init), relayEnv);
}

function apnsAnswers(status: number, body: object | null = null): void {
  fetchSpy.mockImplementation(() =>
    Promise.resolve(
      new Response(body === null ? null : JSON.stringify(body), { status }),
    ),
  );
}

/** What the relay sent to APNs on its `index`th call. */
function sent(index = 0): { url: string; headers: Headers; body: string } {
  const call = fetchSpy.mock.calls[index];
  if (call === undefined) {
    throw new Error(
      `APNs was called ${String(fetchSpy.mock.calls.length)} times`,
    );
  }
  const [input, init] = call;
  expect(init?.method).toBe("POST");
  return {
    url:
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.href
          : input.url,
    headers: new Headers(init?.headers),
    body: init?.body as string,
  };
}

function jwtOf(index = 0): string {
  const authorization = sent(index).headers.get("authorization") ?? "";
  expect(authorization).toMatch(/^bearer /);
  return authorization.slice("bearer ".length);
}

function decodePart(part: string | undefined): unknown {
  return JSON.parse(new TextDecoder().decode(fromBase64url(part ?? "")));
}

beforeEach(() => {
  fetchSpy = vi.spyOn(globalThis, "fetch");
  apnsAnswers(200);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("routing", () => {
  it("answers 404 for any other path", async () => {
    for (const path of ["/", "/v1", "/v1/push/", "/v1/PUSH", "/v2/push"]) {
      const response = await send(push(), testEnv(), { path });
      expect(response.status, path).toBe(404);
    }
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("answers 405 for any other method, naming POST", async () => {
    for (const method of ["GET", "PUT", "DELETE", "PATCH"]) {
      const response = await send(push(), testEnv(), { method });
      expect(response.status, method).toBe(405);
      expect(response.headers.get("allow")).toBe("POST");
    }
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});

describe("refusals", () => {
  const cases: [
    string,
    Record<string, unknown> | string,
    Record<string, string>?,
  ][] = [
    ["a body that is not JSON", "token=abc"],
    ["truncated JSON", '{"token":'],
    ["an array", JSON.stringify([push()])],
    ["null", "null"],
    ["a string", JSON.stringify("push")],
    ["an empty object", {}],
    ["a missing key", without("collapse")],
    ["an extra key", push({ title: "hello" })],
    [
      "a key in another case",
      (({ token, ...rest }) => ({ ...rest, Token: token }))(push()),
    ],
    ["a token in upper case", push({ token: DEVICE.toUpperCase() })],
    ["a token of 63 characters", push({ token: DEVICE.slice(1) })],
    ["a token of 201 characters", push({ token: "a".repeat(201) })],
    ["a token that is not hex", push({ token: "g".repeat(64) })],
    ["a token that is a number", push({ token: 1234 })],
    ["another environment", push({ environment: "development" })],
    ["an environment in upper case", push({ environment: "Sandbox" })],
    ["a blob with padding", push({ blob: `${blob(134)}=` })],
    ["a blob in standard base64", push({ blob: blob().replace(/^./, "+") })],
    ["an empty blob", push({ blob: "" })],
    ["a blob of impossible length", push({ blob: `${blob(135)}A` })],
    [
      "a blob shorter than a sealed payload",
      push({ blob: blob(1 + 65 + 12 + 15) }),
    ],
    ["a blob of another version", push({ blob: blob(200, 0x02) })],
    ["a blob over 2 KiB", push({ blob: blob(2049) })],
    ["a blob that is not a string", push({ blob: 7 })],
    ["an empty collapse id", push({ collapse: "" })],
    ["a collapse id of 65 characters", push({ collapse: "a".repeat(65) })],
    ["a collapse id with a space", push({ collapse: "issue 42" })],
    ["a collapse id with a slash", push({ collapse: "issue/42" })],
    ["a collapse id that is a number", push({ collapse: 42 })],
    ["a body over 3 KiB", `${JSON.stringify(push())}${" ".repeat(3 * 1024)}`],
    ["another content type", push(), { "content-type": "text/plain" }],
    ["a declared length over 3 KiB", push(), { "content-length": "4000" }],
  ];

  it.each(cases)(
    "refuses %s with 400 and a fixed sentence",
    async (_, body, headers) => {
      const response = await send(body, testEnv(), { headers: headers ?? {} });
      expect(response.status).toBe(400);
      expect(await response.json()).toEqual(REFUSAL);
      expect(fetchSpy).not.toHaveBeenCalled();
    },
  );

  it("refuses a body that is not UTF-8", async () => {
    const bytes = new Uint8Array([0x7b, 0xff, 0xfe, 0x7d]);
    const response = await worker.fetch(
      new Request("https://relay.example/v1/push", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: bytes,
      }),
      testEnv(),
    );
    expect(response.status).toBe(400);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("takes the longest token, blob and collapse id the contract allows", async () => {
    const response = await send(
      push({
        token: "f".repeat(200),
        environment: "production",
        blob: blob(2048),
        collapse: `a:${"Z_-9".repeat(15)}xy`,
      }),
    );
    expect(response.status).toBe(200);
  });

  it("takes the shortest token and blob, and no collapse id", async () => {
    const response = await send(
      push({
        token: "0".repeat(64),
        blob: blob(1 + 65 + 12 + 16),
        collapse: null,
      }),
    );
    expect(response.status).toBe(200);
  });

  it("takes a content type with a charset", async () => {
    const response = await send(push(), testEnv(), {
      headers: { "content-type": "application/json; charset=utf-8" },
    });
    expect(response.status).toBe(200);
  });
});

describe("the request to APNs", () => {
  it("goes to the sandbox host for a sandbox token", async () => {
    await send(push({ environment: "sandbox" }));
    expect(sent().url).toBe(
      `https://api.sandbox.push.apple.com/3/device/${DEVICE}`,
    );
  });

  it("goes to the production host for a production token", async () => {
    await send(push({ environment: "production" }));
    expect(sent().url).toBe(`https://api.push.apple.com/3/device/${DEVICE}`);
  });

  it("carries exactly the contract's headers", async () => {
    await send(push({ collapse: "issue-42" }));
    const { headers } = sent();
    expect(Object.fromEntries(headers)).toEqual({
      authorization: expect.stringMatching(
        /^bearer [\w-]+\.[\w-]+\.[\w-]+$/,
      ) as unknown,
      "apns-topic": "io.github.grovolis.panoptes",
      "apns-push-type": "alert",
      "apns-priority": "10",
      "apns-collapse-id": "issue-42",
      "content-type": "application/json",
    });
  });

  it("leaves out the collapse id when none is given", async () => {
    await send(push({ collapse: null }));
    expect(sent().headers.has("apns-collapse-id")).toBe(false);
  });

  it("sends the generic alert with the blob untouched", async () => {
    const sealed = blob(300);
    await send(push({ blob: sealed }));
    expect(sent().body).toBe(
      JSON.stringify({
        aps: {
          alert: { title: "Panoptes", body: "Something needs you." },
          "mutable-content": 1,
          sound: "default",
        },
        p: sealed,
      }),
    );
  });

  it("is sent through the real bindings and secrets too", async () => {
    const response = await exports.default.fetch(
      new Request("https://relay.example/v1/push", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(push()),
      }),
    );
    expect(response.status).toBe(200);
    expect(sent().headers.get("apns-topic")).toBe(env.APNS_TOPIC);
  });
});

describe("the provider token", () => {
  it("is an ES256 JWT with only alg and kid, and only iss and iat", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-08T10:00:00Z"));
    const relayEnv = testEnv();
    await send(push(), relayEnv);
    const [header, claims] = jwtOf().split(".");
    expect(decodePart(header)).toStrictEqual({
      alg: "ES256",
      kid: relayEnv.APNS_KEY_ID,
    });
    expect(decodePart(claims)).toStrictEqual({
      iss: env.APNS_TEAM_ID,
      iat: Date.parse("2026-12-08T10:00:00Z") / 1000,
    });
  });

  it("is signed by the key in APNS_KEY", async () => {
    await send(push());
    const [header, claims, signature] = jwtOf().split(".");
    const publicKey = await crypto.subtle.importKey(
      "jwk",
      JSON.parse(env.TEST_PUBLIC_JWK) as JsonWebKey,
      { name: "ECDSA", namedCurve: "P-256" },
      false,
      ["verify"],
    );
    const valid = await crypto.subtle.verify(
      { name: "ECDSA", hash: "SHA-256" },
      publicKey,
      fromBase64url(signature ?? ""),
      new TextEncoder().encode(`${header ?? ""}.${claims ?? ""}`),
    );
    expect(valid).toBe(true);
  });

  it("is reused for 50 minutes and renewed after", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    const start = Date.parse("2026-12-08T10:00:00Z");
    const relayEnv = testEnv();

    vi.setSystemTime(start);
    await send(push(), relayEnv);
    vi.setSystemTime(start + (50 * 60 - 1) * 1000);
    await send(push(), relayEnv);
    vi.setSystemTime(start + 50 * 60 * 1000);
    await send(push(), relayEnv);

    expect(jwtOf(1)).toBe(jwtOf(0));
    expect(jwtOf(2)).not.toBe(jwtOf(0));
    expect(decodePart(jwtOf(2).split(".")[1])).toMatchObject({
      iat: start / 1000 + 50 * 60,
    });
  });

  it("is renewed at once when Apple says it has expired", async () => {
    const relayEnv = testEnv();
    apnsAnswers(403, { reason: "ExpiredProviderToken" });
    expect((await send(push(), relayEnv)).status).toBe(502);
    apnsAnswers(200);
    await send(push(), relayEnv);
    expect(jwtOf(1)).not.toBe(jwtOf(0));
  });

  it("answers 502 when the key cannot be read", async () => {
    const response = await send(push(), testEnv({ APNS_KEY: "not a key" }));
    expect(response.status).toBe(502);
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});

describe("APNs' answers", () => {
  const cases: [string, number, object | null, number, object | null][] = [
    ["200", 200, null, 200, { sent: true }],
    [
      "410 Unregistered",
      410,
      { reason: "Unregistered", timestamp: 1 },
      410,
      { gone: true },
    ],
    ["410 without a reason", 410, null, 410, { gone: true }],
    ["400 Unregistered", 400, { reason: "Unregistered" }, 410, { gone: true }],
    [
      "400 BadDeviceToken",
      400,
      { reason: "BadDeviceToken" },
      410,
      { gone: true },
    ],
    [
      "400 DeviceTokenNotForTopic",
      400,
      { reason: "DeviceTokenNotForTopic" },
      410,
      { gone: true },
    ],
    ["400 BadCollapseId", 400, { reason: "BadCollapseId" }, 502, null],
    ["400 without a reason", 400, null, 502, null],
    [
      "403 InvalidProviderToken",
      403,
      { reason: "InvalidProviderToken" },
      502,
      null,
    ],
    ["413 PayloadTooLarge", 413, { reason: "PayloadTooLarge" }, 502, null],
    ["429 TooManyRequests", 429, { reason: "TooManyRequests" }, 429, null],
    [
      "500 InternalServerError",
      500,
      { reason: "InternalServerError" },
      502,
      null,
    ],
    [
      "503 ServiceUnavailable",
      503,
      { reason: "ServiceUnavailable" },
      502,
      null,
    ],
  ];

  it.each(cases)("maps %s", async (_, status, body, expected, expectedBody) => {
    apnsAnswers(status, body);
    const response = await send(push());
    expect(response.status).toBe(expected);
    if (expectedBody !== null) {
      expect(await response.json()).toStrictEqual(expectedBody);
    }
  });

  it("maps a network failure to 502", async () => {
    fetchSpy.mockImplementation(() =>
      Promise.reject(new TypeError("network down")),
    );
    expect((await send(push())).status).toBe(502);
  });

  it("maps an answer that is not JSON by its status alone", async () => {
    fetchSpy.mockImplementation(() =>
      Promise.resolve(new Response("<html>oops</html>", { status: 400 })),
    );
    expect((await send(push())).status).toBe(502);
  });
});

describe("rate limits", () => {
  it("answers 429 when the caller sends too often, before reading the body", async () => {
    const response = await send(
      "not even JSON",
      testEnv({ CALLER_LIMIT: limiter(false) }),
    );
    expect(response.status).toBe(429);
    expect(response.headers.get("retry-after")).toBe("60");
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("answers 429 when the token is pushed to too often", async () => {
    const response = await send(
      push(),
      testEnv({ TOKEN_LIMIT: limiter(false) }),
    );
    expect(response.status).toBe(429);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("counts a token and a caller under keys that hold neither", async () => {
    const tokens = limiter();
    const callers = limiter();
    await send(push(), testEnv({ TOKEN_LIMIT: tokens, CALLER_LIMIT: callers }));
    await send(
      push({ token: "e".repeat(64) }),
      testEnv({ TOKEN_LIMIT: tokens, CALLER_LIMIT: callers }),
    );
    expect(callers.keys).toHaveLength(2);
    expect(callers.keys[0]).toBe(callers.keys[1]);
    expect(tokens.keys).toHaveLength(2);
    expect(tokens.keys[0]).not.toBe(tokens.keys[1]);
    for (const key of [...tokens.keys, ...callers.keys]) {
      expect(key).toMatch(/^[\w-]{43}$/);
      expect(key).not.toContain(DEVICE.slice(0, 16));
      expect(key).not.toContain(CALLER);
    }
  });

  it("stops a token after ten pushes in a minute through the real binding", async () => {
    const token = "c".repeat(64);
    const statuses: number[] = [];
    for (let i = 0; i < 11; i += 1) {
      const response = await send(
        push({ token }),
        testEnv({
          TOKEN_LIMIT: env.TOKEN_LIMIT,
          CALLER_LIMIT: env.CALLER_LIMIT,
        }),
      );
      statuses.push(response.status);
    }
    expect(statuses.slice(0, 10)).toStrictEqual(Array<number>(10).fill(200));
    expect(statuses[10]).toBe(429);
  });
});

describe("logging", () => {
  it("never writes a token, a blob or an address", async () => {
    const lines: string[] = [];
    for (const method of ["log", "info", "warn", "error", "debug"] as const) {
      vi.spyOn(console, method).mockImplementation((...args: unknown[]) => {
        lines.push(
          args
            .map((arg) => (typeof arg === "string" ? arg : JSON.stringify(arg)))
            .join(" "),
        );
      });
    }
    const sealed = blob(500);
    const body = push({ blob: sealed });

    apnsAnswers(200);
    await send(body);
    apnsAnswers(410, { reason: "Unregistered" });
    await send(body);
    apnsAnswers(400, { reason: "BadDeviceToken" });
    await send(body);
    apnsAnswers(500, { reason: DEVICE });
    await send(body);
    fetchSpy.mockImplementation(() =>
      Promise.reject(new TypeError(`no route to ${DEVICE}`)),
    );
    await send(body);
    await send({ ...body, extra: true });
    await send(body, testEnv({ TOKEN_LIMIT: limiter(false) }));
    await send(body, testEnv({ CALLER_LIMIT: limiter(false) }));
    await send(body, testEnv({ APNS_KEY: "not a key" }));

    expect(lines.length).toBeGreaterThanOrEqual(9);
    for (const line of lines) {
      expect(line).not.toContain(DEVICE);
      expect(line).not.toContain(sealed.slice(0, 40));
      expect(line).not.toContain(CALLER);
      expect(() => JSON.parse(line) as unknown).not.toThrow();
    }
  });
});
