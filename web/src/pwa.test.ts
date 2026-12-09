import { expect, test, vi } from "vitest";

import { CHECK_EVERY_MS, registerWorker, wantsWorker } from "./pwa";

class FakeWorker extends EventTarget {
  state = "installing";
  postMessage = vi.fn();
}

function setUp(options: { controlled: boolean; waiting?: FakeWorker }) {
  const registration = Object.assign(new EventTarget(), {
    waiting: options.waiting ?? null,
    installing: null as FakeWorker | null,
    update: vi.fn(() => Promise.resolve()),
  });
  const container = Object.assign(new EventTarget(), {
    controller: options.controlled ? {} : null,
    register: vi.fn(() => Promise.resolve(registration)),
  });
  const onUpdate = vi.fn<(apply: () => void) => void>();
  const reload = vi.fn();
  let clock = 0;
  const doc = Object.assign(new EventTarget(), { visibilityState: "visible" });
  const run = registerWorker({
    nav: { serviceWorker: container as unknown as ServiceWorkerContainer },
    onUpdate,
    reload,
    now: () => clock,
    doc: doc as unknown as Document,
  });
  return {
    run,
    registration,
    container,
    onUpdate,
    reload,
    doc,
    tick: (ms: number) => {
      clock += ms;
    },
  };
}

test("the worker is wanted everywhere but on the consent page", () => {
  expect(wantsWorker("/issues", { serviceWorker: {} })).toBe(true);
  expect(wantsWorker("/connect", { serviceWorker: {} })).toBe(false);
  expect(wantsWorker("/", {})).toBe(false);
});

test("registers at the root and offers a version that waits", async () => {
  const waiting = new FakeWorker();
  const s = setUp({ controlled: true, waiting });
  await s.run;
  expect(s.container.register).toHaveBeenCalledWith("/sw.js", { scope: "/" });
  expect(s.onUpdate).toHaveBeenCalledOnce();
  // Applied only when the owner chooses it, and the page reloads once the new worker leads.
  expect(waiting.postMessage).not.toHaveBeenCalled();
  s.onUpdate.mock.calls[0]?.[0]();
  expect(waiting.postMessage).toHaveBeenCalledWith({ type: "skip-waiting" });
  expect(s.reload).not.toHaveBeenCalled();
  s.container.dispatchEvent(new Event("controllerchange"));
  expect(s.reload).toHaveBeenCalledOnce();
});

test("offers a version found later, but not the first worker of a page", async () => {
  const first = setUp({ controlled: false });
  await first.run;
  const installing = new FakeWorker();
  first.registration.installing = installing;
  first.registration.dispatchEvent(new Event("updatefound"));
  installing.state = "installed";
  installing.dispatchEvent(new Event("statechange"));
  expect(first.onUpdate).not.toHaveBeenCalled();

  const later = setUp({ controlled: true });
  await later.run;
  const next = new FakeWorker();
  later.registration.installing = next;
  later.registration.dispatchEvent(new Event("updatefound"));
  next.state = "installed";
  next.dispatchEvent(new Event("statechange"));
  expect(later.onUpdate).toHaveBeenCalledOnce();
});

test("looks for a new version when the app comes back, at most once an hour", async () => {
  const s = setUp({ controlled: true });
  await s.run;
  s.doc.dispatchEvent(new Event("visibilitychange"));
  expect(s.registration.update).not.toHaveBeenCalled();
  s.tick(CHECK_EVERY_MS);
  s.doc.dispatchEvent(new Event("visibilitychange"));
  expect(s.registration.update).toHaveBeenCalledOnce();
  s.doc.dispatchEvent(new Event("visibilitychange"));
  expect(s.registration.update).toHaveBeenCalledOnce();
});
