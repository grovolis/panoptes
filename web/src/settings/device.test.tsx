import { render, screen, waitFor } from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { keyBytes } from "../push";
import { press, stubApi } from "../test-helpers";
import type { Channel } from "./channels";
import { BLOCKED, type DeviceHost, ThisDevice, WHY } from "./device";

// The application server's public key of RFC 8291's example, in parts so that no scanner
// takes the public test key for a secret.
const KEY = [
  "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIg",
  "Dll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8",
].join("");
const ENDPOINT = "https://fcm.googleapis.com/fcm/send/test-not-real";

const CHANNEL: Channel = {
  id: 9,
  name: "iPhone",
  kind: "webpush",
  alerts: true,
  digest: false,
  notices: true,
  enabled: true,
  address_set: true,
};

function browser(options: { subscribed?: boolean; refuse?: boolean } = {}) {
  let permission: NotificationPermission = "default";
  const subscription = {
    endpoint: ENDPOINT,
    options: { applicationServerKey: keyBytes(KEY).buffer },
    toJSON: () => ({ keys: { p256dh: "browser-key", auth: "browser-auth" } }),
    unsubscribe: vi.fn(() => Promise.resolve(true)),
  };
  let held = options.subscribed === true ? subscription : null;
  const pushManager = {
    getSubscription: vi.fn(() => Promise.resolve(held)),
    subscribe: vi.fn(() => {
      if (options.refuse === true) {
        permission = "denied";
        return Promise.reject(new DOMException("Denied", "NotAllowedError"));
      }
      permission = "granted";
      held = subscription;
      return Promise.resolve(subscription);
    }),
  };
  const host: DeviceHost = {
    unsupported: () => null,
    permission: () => permission,
    registration: () =>
      Promise.resolve({ pushManager } as unknown as ServiceWorkerRegistration),
    name: "iPhone",
  };
  return { host, pushManager, subscription };
}

function show(host: DeviceHost, channels: Channel[] = [], props = {}) {
  const handlers = {
    onAdded: vi.fn(),
    onRemove: vi.fn(() => Promise.resolve()),
    onTest: vi.fn(() =>
      Promise.resolve({ outcome: "sent" as const, sentence: null }),
    ),
    ...props,
  };
  const view = render(
    <ThisDevice channels={channels} host={host} {...handlers} />,
  );
  return { ...handlers, view };
}

test("says why a device cannot take notifications", async () => {
  for (const why of ["https", "home-screen", "browser"] as const) {
    const { view } = show({ ...browser().host, unsupported: () => why });
    expect(await screen.findByText(WHY[why])).toBeInTheDocument();
    view.unmount();
  }
  show({ ...browser().host, permission: () => "denied" });
  expect(await screen.findByText(BLOCKED)).toBeInTheDocument();
});

test("says so when the app's worker never started", async () => {
  show({ ...browser().host, registration: () => Promise.resolve(null) });
  expect(await screen.findByText(WHY.worker)).toBeInTheDocument();
});

test("turns notifications on from a tap and adds the device to the list", async () => {
  const api = stubApi({
    "GET /api/settings/notifications/push": { body: { key: KEY } },
    "POST /api/settings/notifications/push": { status: 201, body: CHANNEL },
  });
  const b = browser();
  const shown = show(b.host);
  await screen.findByRole("button", { name: "Turn on notifications" });
  press("Turn on notifications");
  await waitFor(() => {
    expect(shown.onAdded).toHaveBeenCalledOnce();
  });
  expect(b.pushManager.subscribe).toHaveBeenCalledOnce();
  expect(api.calls.at(-1)?.body).toMatchObject({
    endpoint: ENDPOINT,
    name: "iPhone",
  });
  // The list the page reads again now holds it.
  shown.view.rerender(
    <ThisDevice
      channels={[CHANNEL]}
      host={b.host}
      onAdded={shown.onAdded}
      onRemove={shown.onRemove}
      onTest={shown.onTest}
    />,
  );
  expect(
    await screen.findByText("This device gets notifications as iPhone."),
  ).toBeInTheDocument();
});

test("a refusal at the browser's prompt shows how to allow them", async () => {
  stubApi({ "GET /api/settings/notifications/push": { body: { key: KEY } } });
  show(browser({ refuse: true }).host);
  await screen.findByRole("button", { name: "Turn on notifications" });
  press("Turn on notifications");
  expect(await screen.findByText(BLOCKED)).toBeInTheDocument();
});

test("a device the hub knows can send itself a test and be turned off", async () => {
  stubApi({
    "GET /api/settings/notifications/push": { body: { key: KEY } },
    "POST /api/settings/notifications/push/find": {
      body: { channel: CHANNEL },
    },
  });
  const b = browser({ subscribed: true });
  const shown = show(b.host, [CHANNEL]);
  await screen.findByRole("button", { name: "Send a test" });
  press("Send a test");
  expect(await screen.findByText("The test was sent.")).toBeInTheDocument();
  expect(shown.onTest).toHaveBeenCalledWith(9);
  press("Turn off on this device");
  await waitFor(() => {
    expect(shown.onRemove).toHaveBeenCalledWith(9);
  });
  expect(b.subscription.unsubscribe).toHaveBeenCalledOnce();
  expect(
    await screen.findByRole("button", { name: "Turn on notifications" }),
  ).toBeInTheDocument();
});

test("a device removed from the list below is shown as off", async () => {
  stubApi({
    "GET /api/settings/notifications/push": { body: { key: KEY } },
    "POST /api/settings/notifications/push/find": {
      body: { channel: CHANNEL },
    },
  });
  show(browser({ subscribed: true }).host, []);
  expect(
    await screen.findByRole("button", { name: "Turn on notifications" }),
  ).toBeInTheDocument();
});
