// The service worker: registered once the page has loaded, checked for a new version when the
// app comes back into view, and a new version offered rather than swapped in under the owner.

// Long enough apart that an app left open all day asks the hub a handful of times.
export const CHECK_EVERY_MS = 60 * 60 * 1000;

export type WorkerHost = {
  serviceWorker: ServiceWorkerContainer;
};

export type Registering = {
  nav: WorkerHost;
  // Told that a new version waits, with what applies it.
  onUpdate: (apply: () => void) => void;
  reload: () => void;
  now?: () => number;
  doc?: Document;
};

// The consent page stands alone, on a listener that serves no worker.
export function wantsWorker(path: string, nav: object): boolean {
  return path !== "/connect" && "serviceWorker" in nav;
}

export async function registerWorker(options: Registering): Promise<void> {
  const { nav, onUpdate, reload } = options;
  const now = options.now ?? Date.now;
  const doc = options.doc ?? document;
  const registration = await nav.serviceWorker.register("/sw.js", {
    scope: "/",
  });

  function offer(waiting: ServiceWorker) {
    // The first worker of a page that had none is no new version.
    if (nav.serviceWorker.controller === null) return;
    onUpdate(() => {
      nav.serviceWorker.addEventListener("controllerchange", reload, {
        once: true,
      });
      waiting.postMessage({ type: "skip-waiting" });
    });
  }

  if (registration.waiting !== null) offer(registration.waiting);
  registration.addEventListener("updatefound", () => {
    const installing = registration.installing;
    installing?.addEventListener("statechange", () => {
      if (installing.state === "installed") offer(installing);
    });
  });

  let checked = now();
  doc.addEventListener("visibilitychange", () => {
    if (doc.visibilityState !== "visible" || now() - checked < CHECK_EVERY_MS) {
      return;
    }
    checked = now();
    // Offline, or a hub being upgraded: the next look tries again.
    registration.update().catch(() => undefined);
  });
}
