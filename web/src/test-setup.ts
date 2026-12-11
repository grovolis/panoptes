import "@testing-library/jest-dom/vitest";
import { act, cleanup } from "@testing-library/preact";
import { options } from "preact";
import { afterEach, beforeEach, vi } from "vitest";

import { firstReads } from "./ahead";
import { forgetKept, readAhead } from "./kept";

// Preact runs passive effects, and the cleanups of unmounted components, after
// the next paint. Outside act that paint can fall after a file's last test,
// when jsdom's globals are gone, and the cleanups throw. So the paint is
// scheduled here as Preact would (a frame, or 35 ms at most), and a test's
// teardown runs whatever is still waiting for it.
const unpainted = new Set<() => void>();
options.requestAnimationFrame = (flush) => {
  const frame = requestAnimationFrame(paint);
  const timer = setTimeout(paint, 35);
  function paint() {
    cancelAnimationFrame(frame);
    clearTimeout(timer);
    if (unpainted.delete(paint)) flush();
  }
  unpainted.add(paint);
};

beforeEach(() => {
  // No page is read ahead, so that neither the warm-up after sign-in nor a
  // link a test presses adds reads to what it counts; a test of reading
  // ahead gives the pages' first reads itself.
  firstReads(() => []);
  // jsdom does not scroll, and says so on every call; navigating scrolls to the top.
  vi.stubGlobal("scrollTo", vi.fn());
});

afterEach(() => {
  // A test that pinned the clock must not leave it pinned for the next.
  vi.useRealTimers();
  void act(() => {
    cleanup();
    for (const paint of unpainted) paint();
  });
  // The router reads the address, so one test's page must not leak into the next.
  window.history.replaceState(null, "", "/");
  // And what a page remembers there.
  window.localStorage.clear();
  // And the answers the pages keep in memory.
  forgetKept();
  readAhead(false);
  // What a test gave the navigator, which unstubGlobals does not reach.
  for (const name of ["credentials", "userAgent", "maxTouchPoints"]) {
    Reflect.deleteProperty(navigator, name);
  }
});
