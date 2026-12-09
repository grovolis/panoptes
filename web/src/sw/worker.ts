// The service worker: the app's files for when the hub cannot be reached, and the hub's
// notifications. Built on its own to `/sw.js`, with the files to keep written in by
// `vite.config.ts`.
import { CACHE_PREFIX, handling, safePath, shown } from "./rules";

// The worker's own globals, which the page's DOM types do not describe.
type Waiting = Event & { waitUntil(done: Promise<unknown>): void };
type Fetching = Waiting & {
  request: Request;
  respondWith(answer: Promise<Response>): void;
};
type Pushed = Waiting & { data: { json(): unknown } | null };
type Clicked = Waiting & { notification: Notification };
type Window = {
  url: string;
  focus(): Promise<Window>;
  navigate(url: string): Promise<Window | null>;
};
type Worker = {
  registration: ServiceWorkerRegistration;
  location: Location;
  clients: {
    matchAll(options: {
      type: "window";
      includeUncontrolled: boolean;
    }): Promise<Window[]>;
    openWindow(url: string): Promise<unknown>;
    claim(): Promise<void>;
  };
  skipWaiting(): Promise<void>;
  addEventListener(
    type: "install" | "activate",
    on: (e: Waiting) => void,
  ): void;
  addEventListener(type: "fetch", on: (e: Fetching) => void): void;
  addEventListener(type: "push", on: (e: Pushed) => void): void;
  addEventListener(type: "notificationclick", on: (e: Clicked) => void): void;
  addEventListener(type: "message", on: (e: MessageEvent) => void): void;
};

const worker = self as unknown as Worker;

declare const __PANOPTES_FILES__: string[];
declare const __PANOPTES_VERSION__: string;

const FILES = new Set(__PANOPTES_FILES__);
const CACHE = `${CACHE_PREFIX}${__PANOPTES_VERSION__}`;
// The app's page, which the hub serves at every path it does not know.
const PAGE = "/";

worker.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE).then((cache) =>
      // Past the browser's own cache, which may hold an older copy of a file not named by its
      // content.
      cache.addAll(
        [PAGE, ...FILES].map((path) => new Request(path, { cache: "reload" })),
      ),
    ),
  );
});

worker.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) =>
        Promise.all(
          names
            .filter((name) => name.startsWith(CACHE_PREFIX) && name !== CACHE)
            .map((name) => caches.delete(name)),
        ),
      )
      .then(() => worker.clients.claim()),
  );
});

// The page asks for this when the owner chooses to reload into a new version.
worker.addEventListener("message", (event) => {
  if ((event.data as { type?: unknown } | null)?.type === "skip-waiting") {
    void worker.skipWaiting();
  }
});

async function fromCache(request: Request): Promise<Response> {
  const kept = await caches.match(request, { cacheName: CACHE });
  return kept ?? fetch(request);
}

async function page(request: Request): Promise<Response> {
  try {
    return await fetch(request);
  } catch (failed) {
    const kept = await caches.match(PAGE, { cacheName: CACHE });
    if (kept !== undefined) return kept;
    throw failed;
  }
}

worker.addEventListener("fetch", (event) => {
  const { request } = event;
  const how = handling(
    new URL(request.url),
    worker.location.origin,
    request.method,
    request.mode === "navigate",
    FILES,
  );
  if (how === "file") event.respondWith(fromCache(request));
  else if (how === "page") event.respondWith(page(request));
});

worker.addEventListener("push", (event) => {
  let data: unknown = null;
  try {
    data = event.data?.json() ?? null;
  } catch {
    // Shown all the same, in the app's own words.
  }
  const { title, body, path } = shown(data);
  event.waitUntil(
    worker.registration.showNotification(title, {
      body,
      icon: "/icon-192.png",
      data: { path },
    }),
  );
});

worker.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const data = event.notification.data as { path?: unknown } | null;
  const target = new URL(safePath(data?.path), worker.location.origin).href;
  event.waitUntil(
    worker.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then(async (open) => {
        const window = open.find(
          (client) => new URL(client.url).origin === worker.location.origin,
        );
        if (window === undefined) {
          await worker.clients.openWindow(target);
          return;
        }
        // A window the worker does not control yet cannot be moved; it is brought forward.
        const moved = await window.navigate(target).catch(() => null);
        await (moved ?? window).focus();
      }),
  );
});
