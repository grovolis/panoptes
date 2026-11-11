import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/preact";
import { afterEach } from "vitest";

afterEach(() => {
  cleanup();
  // The router reads the address, so one test's page must not leak into the next.
  window.history.replaceState(null, "", "/");
});
