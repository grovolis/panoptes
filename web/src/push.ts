// This device's notifications: whether the browser can take them, and subscribing it to the
// hub's key or ending that. The browser's endpoint is a secret like any channel's address, so it
// is only ever sent in a body, and the hub never gives it back.
import { api } from "./api";
import type { Channel } from "./settings/channels";

export const PUSH = "/api/settings/notifications/push";

export type Unsupported = "https" | "home-screen" | "browser";

type Place = {
  isSecureContext: boolean;
  navigator: Navigator;
  matchMedia?: (query: string) => { matches: boolean };
};

export function isAppleTouch(userAgent: string, touchPoints: number): boolean {
  // An iPad asks for the desktop site and says it is a Mac, but a Mac has no touch screen.
  return (
    /iPhone|iPad|iPod/.test(userAgent) ||
    (/Macintosh/.test(userAgent) && touchPoints > 1)
  );
}

function standalone(place: Place): boolean {
  const media =
    place.matchMedia?.("(display-mode: standalone)").matches ?? false;
  return (
    media || (place.navigator as { standalone?: boolean }).standalone === true
  );
}

// Why this browser cannot take notifications here, or null when it can.
export function unsupported(place: Place = window): Unsupported | null {
  if (!place.isSecureContext) return "https";
  const nav = place.navigator;
  const able =
    "serviceWorker" in nav &&
    "PushManager" in globalThis &&
    "Notification" in globalThis;
  if (able) return null;
  // Safari on iPhone and iPad offers notifications only to an app on the Home Screen.
  if (isAppleTouch(nav.userAgent, nav.maxTouchPoints) && !standalone(place)) {
    return "home-screen";
  }
  return "browser";
}

// The channel's first name, which the owner may change in the list.
export function deviceName(userAgent: string, touchPoints: number): string {
  if (/iPhone|iPod/.test(userAgent)) return "iPhone";
  if (isAppleTouch(userAgent, touchPoints)) return "iPad";
  const browser = /Edg\//.test(userAgent)
    ? "Edge"
    : /Firefox\//.test(userAgent)
      ? "Firefox"
      : /Chrome\//.test(userAgent)
        ? "Chrome"
        : /Safari\//.test(userAgent)
          ? "Safari"
          : "Browser";
  const system = /Android/.test(userAgent)
    ? "Android"
    : /Windows/.test(userAgent)
      ? "Windows"
      : /Macintosh/.test(userAgent)
        ? "Mac"
        : /Linux|CrOS/.test(userAgent)
          ? "Linux"
          : null;
  return system === null ? browser : `${browser} on ${system}`;
}

export function keyBytes(key: string): Uint8Array<ArrayBuffer> {
  const base64 = key.replace(/-/g, "+").replace(/_/g, "/");
  const padded = base64 + "=".repeat((4 - (base64.length % 4)) % 4);
  const text = atob(padded);
  const bytes = new Uint8Array(new ArrayBuffer(text.length));
  for (let i = 0; i < text.length; i++) bytes[i] = text.charCodeAt(i);
  return bytes;
}

function sameKey(subscription: PushSubscription, key: string): boolean {
  const held = subscription.options.applicationServerKey;
  if (held === null) return false;
  const a = new Uint8Array(held);
  const b = keyBytes(key);
  return a.length === b.length && a.every((byte, i) => byte === b[i]);
}

export async function hubKey(): Promise<string> {
  return (await api<{ key: string }>("GET", PUSH)).key;
}

// The channel this browser's subscription already is, if the hub keeps it and the browser's
// subscription is to the hub's present key.
export async function thisDevice(
  registration: ServiceWorkerRegistration,
  key: string,
): Promise<Channel | null> {
  const subscription = await registration.pushManager.getSubscription();
  if (subscription === null || !sameKey(subscription, key)) return null;
  const found = await api<{ channel: Channel | null }>("POST", `${PUSH}/find`, {
    endpoint: subscription.endpoint,
  });
  return found.channel;
}

// Called straight from the owner's tap, since Safari asks for permission only then.
export async function subscribe(
  registration: ServiceWorkerRegistration,
  key: string,
  name: string,
): Promise<Channel> {
  const held = await registration.pushManager.getSubscription();
  // One made for a key the hub no longer has hears nothing; a new one replaces it.
  if (held !== null && !sameKey(held, key)) await held.unsubscribe();
  const subscription = await registration.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: keyBytes(key),
  });
  const keys = subscription.toJSON().keys ?? {};
  return api<Channel>("POST", PUSH, {
    endpoint: subscription.endpoint,
    key: keys.p256dh,
    auth: keys.auth,
    name,
  });
}

export async function unsubscribe(
  registration: ServiceWorkerRegistration,
): Promise<void> {
  const held = await registration.pushManager.getSubscription();
  await held?.unsubscribe();
}
