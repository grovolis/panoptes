import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/preact";
import { afterEach, beforeEach, vi } from "vitest";

beforeEach(() => {
  // jsdom does not scroll, and says so on every call; navigating scrolls to the top.
  vi.stubGlobal("scrollTo", vi.fn());
});

afterEach(() => {
  cleanup();
  // The router reads the address, so one test's page must not leak into the next.
  window.history.replaceState(null, "", "/");
  // And the overview remembers its hosts view.
  window.localStorage.clear();
  // What a test gave the navigator, which unstubGlobals does not reach.
  for (const name of ["credentials", "userAgent", "maxTouchPoints"]) {
    Reflect.deleteProperty(navigator, name);
  }
});
