import { expect, test, vi } from "vitest";

import {
  deviceName,
  keyBytes,
  subscribe,
  thisDevice,
  unsupported,
} from "./push";
import { stubApi } from "./test-helpers";

// The application server's public key of RFC 8291's example, in parts so that no scanner
// takes the public test key for a secret.
const KEY = [
  "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIg",
  "Dll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8",
].join("");
const OTHER = [
  "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcx",
  "aOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
].join("");
const ENDPOINT = "https://fcm.googleapis.com/fcm/send/test-not-real";

const IPHONE =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X) AppleWebKit/605.1.15 Safari/604.1";
const IPAD =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Safari/605.1.15";
const WINDOWS =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/150.0 Safari/537.36 Edg/150.0";
const ANDROID =
  "Mozilla/5.0 (Linux; Android 16) AppleWebKit/537.36 Chrome/150.0 Mobile Safari/537.36";
const MAC_FIREFOX =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 15.0; rv:150.0) Gecko/20100101 Firefox/150.0";

function place(options: {
  secure?: boolean;
  able?: boolean;
  userAgent?: string;
  touch?: number;
  standalone?: boolean;
}) {
  if (options.able === false) {
    vi.stubGlobal("PushManager", undefined);
  } else {
    // Only whether they exist is asked.
    vi.stubGlobal("PushManager", {});
    vi.stubGlobal("Notification", {});
  }
  const nav = {
    userAgent: options.userAgent ?? WINDOWS,
    maxTouchPoints: options.touch ?? 0,
    ...(options.able === false ? {} : { serviceWorker: {} }),
  } as unknown as Navigator;
  return {
    isSecureContext: options.secure ?? true,
    navigator: nav,
    matchMedia: () => ({ matches: options.standalone ?? false }),
  };
}

test("says why a browser cannot take notifications", () => {
  expect(unsupported(place({ secure: false }))).toBe("https");
  expect(unsupported(place({}))).toBeNull();
  // Safari on iPhone offers them only to an app on the Home Screen, and an iPad says it is a Mac.
  expect(unsupported(place({ able: false, userAgent: IPHONE }))).toBe(
    "home-screen",
  );
  expect(unsupported(place({ able: false, userAgent: IPAD, touch: 5 }))).toBe(
    "home-screen",
  );
  expect(
    unsupported(place({ able: false, userAgent: IPHONE, standalone: true })),
  ).toBe("browser");
  expect(unsupported(place({ able: false, userAgent: WINDOWS }))).toBe(
    "browser",
  );
});

test("names the device the way its owner would", () => {
  expect(deviceName(IPHONE, 5)).toBe("iPhone");
  expect(deviceName(IPAD, 5)).toBe("iPad");
  expect(deviceName(WINDOWS, 0)).toBe("Edge on Windows");
  expect(deviceName(ANDROID, 5)).toBe("Chrome on Android");
  expect(deviceName(MAC_FIREFOX, 0)).toBe("Firefox on Mac");
  expect(deviceName("Something", 0)).toBe("Browser");
});

test("reads the hub's key as the bytes a browser subscribes with", () => {
  const bytes = keyBytes(KEY);
  expect(bytes.length).toBe(65);
  expect(bytes[0]).toBe(4);
});

function registration(held: { key: string } | null) {
  const made = (key: string) => ({
    endpoint: ENDPOINT,
    options: { applicationServerKey: keyBytes(key).buffer },
    toJSON: () => ({ keys: { p256dh: "browser-key", auth: "browser-auth" } }),
    unsubscribe: vi.fn(() => Promise.resolve(true)),
  });
  const current = held === null ? null : made(held.key);
  const pushManager = {
    getSubscription: vi.fn(() => Promise.resolve(current)),
    subscribe: vi.fn((options: { applicationServerKey: Uint8Array }) => {
      expect(options).toMatchObject({ userVisibleOnly: true });
      return Promise.resolve(made(KEY));
    }),
  };
  return {
    current,
    pushManager,
    registration: { pushManager } as unknown as ServiceWorkerRegistration,
  };
}

const CHANNEL = {
  id: 9,
  name: "Edge on Windows",
  kind: "webpush",
  alerts: true,
  digest: false,
  notices: true,
  enabled: true,
  address_set: true,
};

test("subscribes to the hub's key and sends the endpoint only in a body", async () => {
  const api = stubApi({
    "POST /api/settings/notifications/push": { status: 201, body: CHANNEL },
  });
  const r = registration(null);
  expect(await subscribe(r.registration, KEY, "Edge on Windows")).toEqual(
    CHANNEL,
  );
  expect(r.pushManager.subscribe).toHaveBeenCalledOnce();
  const sent = api.calls.find((c) => c.method === "POST");
  expect(sent?.path).toBe("/api/settings/notifications/push");
  expect(sent?.body).toEqual({
    endpoint: ENDPOINT,
    key: "browser-key",
    auth: "browser-auth",
    name: "Edge on Windows",
  });
});

test("a subscription to a key the hub no longer has is replaced", async () => {
  stubApi({
    "POST /api/settings/notifications/push": { status: 201, body: CHANNEL },
  });
  const r = registration({ key: OTHER });
  await subscribe(r.registration, KEY, "x");
  expect(r.current?.unsubscribe).toHaveBeenCalledOnce();
});

test("finds this device's channel only for a subscription to the hub's key", async () => {
  const api = stubApi({
    "POST /api/settings/notifications/push/find": {
      body: { channel: CHANNEL },
    },
  });
  expect(
    await thisDevice(registration({ key: KEY }).registration, KEY),
  ).toEqual(CHANNEL);
  expect(api.calls.at(-1)?.body).toEqual({ endpoint: ENDPOINT });
  expect(
    await thisDevice(registration({ key: OTHER }).registration, KEY),
  ).toBeNull();
  expect(await thisDevice(registration(null).registration, KEY)).toBeNull();
  expect(api.calls).toHaveLength(1);
});
